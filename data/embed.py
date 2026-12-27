"""Embed LongMemEval with Qwen3-Embedding-0.6B. Needs torch, transformers and a GPU.

    python data/embed.py CACHE_DIR

CACHE_DIR holds longmemeval/longmemeval_s_cleaned.json and qwen3-embedding-0.6b/.
Every distinct turn is embedded once as a document. User turns and benchmark
questions are embedded again as queries, because the model expects an instruction
in front of a query. Output goes to CACHE_DIR/vectors and never into the repository.
"""

import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer

DATA_SHA256 = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
TASK = "Given a web search query, retrieve relevant passages that answer the query"
LIMIT = 512                    # Tokens per text. Longer turns are cut.
BUDGET = 16 * 1024             # Padded tokens per batch.


def query_text(text: str) -> str:
    return f"Instruct: {TASK}\nQuery:{text}"


class Embedder:
    def __init__(self, path: Path):
        self.tokenizer = AutoTokenizer.from_pretrained(path, padding_side="left")
        # Stay inside dedicated memory. Spilling into shared memory is far slower.
        torch.cuda.set_per_process_memory_fraction(0.5)
        self.model = AutoModel.from_pretrained(path, dtype=torch.float16).cuda().eval()

    @torch.inference_mode()
    def __call__(self, texts: list) -> np.ndarray:
        ids = []
        for start in range(0, len(texts), 4096):
            ids += self.tokenizer(texts[start:start + 4096], truncation=True,
                                  max_length=LIMIT)["input_ids"]
        order = sorted(range(len(ids)), key=lambda i: len(ids[i]))
        out = np.zeros((len(ids), self.model.config.hidden_size), dtype=np.float16)
        done, shown, start = 0, 0, time.time()
        while done < len(order):
            # Lengths ascend, so the last member of a batch sets its width.
            size = 1
            while (done + size < len(order) and size < 256
                   and (size + 1) * len(ids[order[done + size]]) <= BUDGET):
                size += 1
            batch = order[done:done + size]
            padded = self.tokenizer.pad({"input_ids": [ids[i] for i in batch]}, pad_to_multiple_of=16,
                                        return_tensors="pt").to("cuda")
            last = self.model(**padded, use_cache=False).last_hidden_state[:, -1].float()
            out[batch] = torch.nn.functional.normalize(last, dim=1).cpu().numpy()
            done += size
            if done - shown >= 10000:
                shown = done
                print(f"  {done}/{len(order)} texts, {time.time() - start:.0f} s", flush=True)
        return out


def self_test(embed: Embedder) -> None:
    """Scores published on the model card for its own example."""
    q = embed([query_text("What is the capital of China?"), query_text("Explain gravity")])
    d = embed(["The capital of China is Beijing.",
               "Gravity is a force that attracts two bodies towards each other. It gives weight to "
               "physical objects and is responsible for the movement of planets around the sun."])
    scores = q.astype(np.float32) @ d.astype(np.float32).T
    expected = np.array([[0.7646, 0.1414], [0.1355, 0.6000]])
    print("Model card example:", np.round(scores, 4).tolist())
    if np.abs(scores - expected).max() > 0.02:
        raise SystemExit("Embeddings disagree with the model card")


def main(cache: Path) -> None:
    raw = (cache / "longmemeval/longmemeval_s_cleaned.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != DATA_SHA256:
        raise SystemExit("Unexpected dataset revision")
    data = json.loads(raw)
    documents, queries = {}, {}
    for item in data:
        queries.setdefault(item["question"], len(queries))
        for session in item["haystack_sessions"]:
            for turn in session:
                documents.setdefault(f"{turn['role']}: {turn['content']}", len(documents))
                if turn["role"] == "user":
                    queries.setdefault(turn["content"], len(queries))
    embed = Embedder(cache / "qwen3-embedding-0.6b")
    self_test(embed)
    out = cache / "vectors"
    out.mkdir(exist_ok=True)
    print(f"{len(queries)} queries", flush=True)
    np.save(out / "queries.npy", embed([query_text(t) for t in queries]))
    print(f"{len(documents)} documents", flush=True)
    np.save(out / "documents.npy", embed(list(documents)))
    # Row numbers follow first appearance in the dataset, so no text is stored here.
    print("Saved", out)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
