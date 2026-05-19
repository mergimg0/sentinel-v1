"""Neural scorer training data pipeline — Level 7.

Collects labeled (injection_text, adoption_outcome) pairs from the scoring
pipeline. Tracks readiness for model training. Exports train/eval splits.
Generates standalone training scripts for distilbert fine-tuning.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import config

logger = logging.getLogger("sentinel")

TRAINING_READY_MIN_EXAMPLES = 500
TRAINING_READY_MIN_MODES = 3
TRAINING_READY_BALANCE_RANGE = (0.2, 0.8)  # adopted_pct must be between 20-80%


class NeuralTrainingPipeline:
    """Collect training data for the neural scorer."""

    def __init__(self, state_dir: Path | None = None):
        self.state_dir = state_dir or config.STATE_DIR
        self.data_dir = self.state_dir / "neural_scorer"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.training_data_path = self.data_dir / "training_data.jsonl"

    def record_training_example(
        self,
        injection_text: str,
        mode: str,
        category: str,
        context_prompt: str,
        adopted: bool,
        response_quality: float,
        explicit: bool = False,
    ) -> None:
        """Append a labeled training example."""
        entry = {
            "injection": injection_text[:1000],
            "mode": mode,
            "category": category,
            "context_prompt": context_prompt[:500],
            "adopted": adopted,
            "response_quality": response_quality,
            "explicit": explicit,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        with self.training_data_path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def read_all_examples(self) -> list[dict]:
        """Read all training examples."""
        if not self.training_data_path.exists():
            return []
        entries = []
        for line in self.training_data_path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return entries

    def export_dataset(self, min_examples: int = 100) -> dict:
        """Export training data as train/eval split (80/20).

        Returns {train, eval, stats} or {error} if insufficient data.
        """
        examples = self.read_all_examples()
        if len(examples) < min_examples:
            return {
                "error": f"Insufficient data: {len(examples)}/{min_examples} examples",
                "total": len(examples),
            }

        # Shuffle deterministically by timestamp hash
        examples.sort(key=lambda e: hash(e.get("ts", "")))
        split_idx = int(len(examples) * 0.8)
        train = examples[:split_idx]
        eval_set = examples[split_idx:]

        adopted_count = sum(1 for e in examples if e["adopted"])
        modes = set(e["mode"] for e in examples)
        categories = set(e.get("category", "") for e in examples if e.get("category"))

        return {
            "train": train,
            "eval": eval_set,
            "stats": {
                "total": len(examples),
                "train_size": len(train),
                "eval_size": len(eval_set),
                "adopted_pct": round(adopted_count / len(examples), 3),
                "modes": sorted(modes),
                "categories": sorted(categories),
            },
        }

    def compute_readiness(self) -> dict:
        """Check if enough data exists for training."""
        examples = self.read_all_examples()
        total = len(examples)
        adopted_count = sum(1 for e in examples if e.get("adopted"))
        adopted_pct = adopted_count / total if total > 0 else 0.0
        modes = set(e.get("mode", "") for e in examples)
        categories = set(e.get("category", "") for e in examples if e.get("category"))

        ready = (
            total >= TRAINING_READY_MIN_EXAMPLES
            and TRAINING_READY_BALANCE_RANGE[0] <= adopted_pct <= TRAINING_READY_BALANCE_RANGE[1]
            and len(modes) >= TRAINING_READY_MIN_MODES
        )

        return {
            "total_examples": total,
            "adopted_pct": round(adopted_pct, 3),
            "unique_modes": sorted(modes),
            "unique_categories": sorted(categories),
            "ready": ready,
            "requirements": {
                "min_examples": TRAINING_READY_MIN_EXAMPLES,
                "min_modes": TRAINING_READY_MIN_MODES,
                "balance_range": list(TRAINING_READY_BALANCE_RANGE),
            },
        }

    def generate_training_script(self) -> str:
        """Generate a standalone Python training script.

        Returns the script content as a string. The script:
        1. Reads training_data.jsonl
        2. Fine-tunes distilbert-base-uncased on binary classification
        3. Saves model to neural_scorer/model/
        """
        data_path = str(self.training_data_path)
        model_dir = str(self.data_dir / "model")

        return f'''#!/usr/bin/env python3
"""Neural Scorer Training — auto-generated by Sentinel.

Reads: {data_path}
Saves: {model_dir}

Requirements: pip install transformers torch scikit-learn
"""

import json
import os
from pathlib import Path

import torch
from sklearn.metrics import accuracy_score, roc_auc_score
from sklearn.model_selection import train_test_split
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    Trainer,
    TrainingArguments,
)

DATA_PATH = Path("{data_path}")
MODEL_DIR = Path("{model_dir}")

def load_data():
    examples = []
    for line in DATA_PATH.read_text().strip().split("\\n"):
        if line.strip():
            examples.append(json.loads(line))
    texts = [f"{{e['injection']}} [SEP] {{e['context_prompt']}}" for e in examples]
    labels = [1 if e["adopted"] else 0 for e in examples]
    return texts, labels

class ScorerDataset(torch.utils.data.Dataset):
    def __init__(self, encodings, labels):
        self.encodings = encodings
        self.labels = labels
    def __getitem__(self, idx):
        item = {{k: v[idx] for k, v in self.encodings.items()}}
        item["labels"] = torch.tensor(self.labels[idx])
        return item
    def __len__(self):
        return len(self.labels)

def compute_metrics(pred):
    labels = pred.label_ids
    preds = pred.predictions.argmax(-1)
    probs = torch.softmax(torch.tensor(pred.predictions), dim=-1)[:, 1].numpy()
    return {{
        "accuracy": accuracy_score(labels, preds),
        "auc": roc_auc_score(labels, probs) if len(set(labels)) > 1 else 0.0,
    }}

def main():
    texts, labels = load_data()
    print(f"Loaded {{len(texts)}} examples ({{sum(labels)}} adopted, {{len(labels)-sum(labels)}} dismissed)")

    train_texts, eval_texts, train_labels, eval_labels = train_test_split(
        texts, labels, test_size=0.2, stratify=labels, random_state=42
    )

    tokenizer = AutoTokenizer.from_pretrained("distilbert-base-uncased")
    model = AutoModelForSequenceClassification.from_pretrained("distilbert-base-uncased", num_labels=2)

    train_enc = tokenizer(train_texts, truncation=True, padding=True, max_length=256)
    eval_enc = tokenizer(eval_texts, truncation=True, padding=True, max_length=256)

    train_ds = ScorerDataset(train_enc, train_labels)
    eval_ds = ScorerDataset(eval_enc, eval_labels)

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    args = TrainingArguments(
        output_dir=str(MODEL_DIR),
        num_train_epochs=3,
        per_device_train_batch_size=16,
        per_device_eval_batch_size=16,
        learning_rate=2e-5,
        evaluation_strategy="epoch",
        save_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="auc",
    )

    trainer = Trainer(
        model=model,
        args=args,
        train_dataset=train_ds,
        eval_dataset=eval_ds,
        compute_metrics=compute_metrics,
    )

    trainer.train()
    trainer.save_model(str(MODEL_DIR))
    tokenizer.save_pretrained(str(MODEL_DIR))
    print(f"Model saved to {{MODEL_DIR}}")

if __name__ == "__main__":
    main()
'''
