"""Serve a ModelDev model in the OpenAI chat format on this computer, so PromptBench can test prompts against it.

python examples/local_model.py runs/books --adapter runs/books-lora.safetensors
"""

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from modeldev import checkpoint, device, finetune
from modeldev.generate import generate_ids
from modeldev.prompting import chat_ids

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("model", type=Path)
parser.add_argument("--adapter", type=Path)
parser.add_argument("--port", type=int, default=8791)
options = parser.parse_args()
model, tokenizer, _ = checkpoint.load_model(options.model, device.select())
if options.adapter:
    finetune.apply_adapter(options.adapter, model)
lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["content-length"])))
        ids = chat_ids(request["messages"][-1]["content"], tokenizer)
        limit = min(int(request.get("max_tokens", 24)), 128)
        if len(ids) + limit > model.config.context:
            return self.reply(400, {"error": "the prompt is too long for this model"})
        with lock:
            answer = list(generate_ids(model, ids, limit=limit, temperature=0, stop=tokenizer.end))
        self.reply(
            200,
            {
                "choices": [{"message": {"role": "assistant", "content": tokenizer.decode(answer)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": len(ids), "completion_tokens": len(answer)},
            },
        )

    def reply(self, status: int, data: object) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


print(f"http://127.0.0.1:{options.port}/v1", flush=True)
HTTPServer(("127.0.0.1", options.port), Handler).serve_forever()
