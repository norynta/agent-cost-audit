"""Does Norynta Runtime lower an agent's cost per successful task?

Runs the same agent on the same tasks: straight to the model, and through the
Runtime proxy. Everything the agent sees is synthetic and deterministic. Only the model
varies. See README.md for the plan, which was written before the main run.

    pip install anthropic
    agent-cost-audit proxy --port 8787 --upstream https://api.anthropic.com --max-retries 3
    python run.py --arm direct  --base-url https://api.anthropic.com --out results.jsonl
    python run.py --arm runtime --base-url http://127.0.0.1:8787     --out results.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import anthropic

SYSTEM = (
    "You are an operations agent for an online shop. Use the tools to find the answer, "
    "then call submit_answer once. Keep working until the task is complete. Never guess a number."
)
MAX_TURNS = 25
PAGE = 5


def _tool(name: str, description: str, /, **props: str) -> dict:
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": {k: {"type": t} for k, t in props.items()},
            "required": list(props),
        },
    }


TOOLS = [
    _tool("find_customer", "Look up a customer id by exact name.", name="string"),
    _tool("list_orders", "List a customer's orders, 5 per page. Pages start at 1.", customer_id="string", page="integer"),
    _tool("get_order", "Get one order with its amount in USD and status.", order_id="string"),
    _tool("start_export", "Start an export of a customer's order totals. Returns a job id.", customer_id="string"),
    _tool("get_export", "Get an export job: its status and, when done, the totals by order status.", job_id="string"),
    _tool("submit_answer", "Submit the final answer as a number.", answer="number"),
]

NAMES = ["Alder Goods", "Birch Supply", "Cedar Works", "Dune Trading", "Elm Outfitters",
         "Fern Studio", "Grove Market", "Harbor Kits", "Iris Paper", "Juniper Tools"]


class Shop:
    """One task's private world. `fault` is what goes wrong in it."""

    def __init__(self, task: dict) -> None:
        self.task = task
        rng = random.Random(f"shop-{task['seed']}")
        self.customers = {n: f"C{100 + i}" for i, n in enumerate(NAMES)}
        self.orders: dict[str, dict] = {}
        for cid in self.customers.values():
            for _ in range(rng.randint(4, 9)):
                oid = f"O{1000 + len(self.orders)}"
                self.orders[oid] = {
                    "order_id": oid, "customer_id": cid, "amount_usd": rng.randint(10, 400),
                    "status": rng.choice(["shipped", "refunded", "pending"]),
                }
        self.cid = self.customers[task["customer"]]
        mine = [o for o in self.orders.values() if o["customer_id"] == self.cid]
        self.answer = sum(o["amount_usd"] for o in mine if o["status"] == task["status"])
        self.calls: dict[str, int] = {}
        self.submitted: float | None = None

    def call(self, name: str, args: dict) -> str:
        n = self.calls[name] = self.calls.get(name, 0) + 1
        fault, depth = self.task["fault"], self.task["depth"]
        if name == "submit_answer":
            self.submitted = float(args["answer"])
            return "Answer received."
        if name == "find_customer":
            return json.dumps({"customer_id": self.customers.get(args["name"])})
        if name == "list_orders":
            if fault == "dead" or (fault == "transient" and n <= depth):
                return "Error: 504 upstream timeout"
            ids = [o["order_id"] for o in self.orders.values() if o["customer_id"] == args["customer_id"]]
            page = int(args["page"])
            return json.dumps({"orders": ids[(page - 1) * PAGE : page * PAGE], "has_more": len(ids) > page * PAGE})
        if name == "get_order":
            return json.dumps(self.orders.get(args["order_id"], {"error": "not found"}))
        if name == "start_export":
            if fault != "polling":
                return "Error: exports are not enabled for this account"
            return json.dumps({"job_id": f"J-{args['customer_id']}"})
        if name == "get_export":
            if fault != "polling":
                return "Error: no such job"
            if n <= depth:
                return json.dumps({"status": "processing"})
            totals: dict[str, int] = {}
            for o in self.orders.values():
                if f"J-{o['customer_id']}" == args["job_id"]:
                    totals[o["status"]] = totals.get(o["status"], 0) + o["amount_usd"]
            return json.dumps({"status": "done", "totals_usd": totals})
        return "Error: unknown tool"


def tasks() -> list[dict]:
    """20 tasks: 8 healthy, 4 with a tool that recovers, 4 with a slow job, 4 with a tool that never works."""
    plan = [("healthy", 0)] * 8 + [("transient", d) for d in (1, 2, 3, 4)]
    plan += [("polling", d) for d in (1, 2, 4, 6)] + [("dead", 0)] * 4
    out = []
    for i, (fault, depth) in enumerate(plan):
        customer, status = NAMES[i % len(NAMES)], ("shipped", "refunded", "pending")[i % 3]
        prompt = f"What is the total USD amount of {customer}'s orders with status '{status}'? Submit 0 if there are none."
        if fault == "polling":
            prompt += " Use an export: this customer's order list is too long to read by hand."
        out.append({"id": f"{fault}-{i}", "seed": i, "fault": fault, "depth": depth,
                    "customer": customer, "status": status, "prompt": prompt})
    return out


def run_task(client: anthropic.Anthropic, model: str, task: dict, arm: str, rep: int) -> dict:
    shop = Shop(task)
    session = f"{arm}-{task['id']}-{rep}-{uuid.uuid4().hex[:6]}"
    headers = {"X-Norynta-Session": session, "X-Norynta-Trace-Id": session}
    messages: list[dict] = [{"role": "user", "content": task["prompt"]}]
    steps: list[dict] = []
    end, started = "max_turns", time.time()
    for _ in range(MAX_TURNS):
        try:
            resp = client.messages.create(
                model=model, max_tokens=2000, system=SYSTEM, tools=TOOLS, messages=messages, extra_headers=headers
            )
        except anthropic.APIStatusError as err:
            body = err.body if isinstance(err.body, dict) else {}
            code = str((body.get("error") or {}).get("code") or "")
            end = code if code.startswith("norynta_") else f"api_error_{err.status_code}"
            break
        except anthropic.APIConnectionError:
            end = "api_error_connection"
            break
        step = {"in": resp.usage.input_tokens, "out": resp.usage.output_tokens, "tools": []}
        steps.append(step)
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type == "tool_use":
                output = shop.call(block.name, block.input)
                step["tools"].append([block.name, block.input, output])
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
        if shop.submitted is not None:
            end = "submitted"
            break
        if resp.stop_reason != "tool_use":
            end = f"stopped_{resp.stop_reason}"
            break
        messages.append({"role": "user", "content": results})
    return {
        "arm": arm, "model": model, "task": task["id"], "fault": task["fault"], "depth": task["depth"], "rep": rep,
        "session": session, "success": shop.submitted is not None and abs(shop.submitted - shop.answer) < 0.01,
        "submitted": shop.submitted, "answer": shop.answer, "end": end, "seconds": round(time.time() - started, 1),
        "steps": steps,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--arm", required=True, choices=["direct", "runtime", "runtime-5", "runtime-10"])
    p.add_argument("--base-url", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--model", default="claude-haiku-5-5")
    p.add_argument("--reps", type=int, default=5)
    p.add_argument("--workers", type=int, default=8)
    args = p.parse_args()
    client = anthropic.Anthropic(base_url=args.base_url, timeout=120, max_retries=8)
    lock = threading.Lock()

    def job(pair: tuple[int, dict]) -> None:
        row = run_task(client, args.model, pair[1], args.arm, pair[0])
        with lock, open(args.out, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(job, [(r, t) for r in range(args.reps) for t in tasks()]))


if __name__ == "__main__":
    main()
