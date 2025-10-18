from typing import Any, override

import torch
import torch.nn as nn
from torch.utils.data import DataLoader
from transformers import AutoModelForTokenClassification
from seqeval.metrics import f1_score, precision_score, recall_score

from .base import BaseModel, TrainingMetrics, EvaluationMetrics


class BERTForNER(BaseModel):
    model_name: str
    num_labels: int
    label2id: dict[str, int]
    id2label: dict[int, str]

    def __init__(
        self,
        model_name: str,
        num_labels: int,
        label2id: dict[str, int],
        id2label: dict[int, str],
        device: str | None = None,
    ) -> None:
        super().__init__(device=device)
        self.model_name = model_name
        self.num_labels = num_labels
        self.label2id = label2id
        self.id2label = id2label

    @override
    def build_model(self) -> nn.Module:
        model = AutoModelForTokenClassification.from_pretrained(
            self.model_name,
            num_labels=self.num_labels,
            id2label=self.id2label,
            label2id=self.label2id,
        )
        return model

    @override
    def compute_metrics(
        self,
        outputs: torch.Tensor,
        labels: torch.Tensor,
        attention_mask: torch.Tensor | None = None,
    ) -> dict[str, float]:
        predictions = torch.argmax(outputs, dim=-1)

        # Convert to label strings and remove special tokens (-100)
        pred_labels = []
        true_labels = []

        for pred, true in zip(predictions, labels):
            pred_seq = []
            true_seq = []
            for p, t in zip(pred, true):
                if t != -100:  # Ignore special tokens and padding
                    pred_seq.append(self.id2label[p.item()])
                    true_seq.append(self.id2label[t.item()])

            if pred_seq:  # Only add non-empty sequences
                pred_labels.append(pred_seq)
                true_labels.append(true_seq)

        metrics = {}
        if pred_labels and true_labels:
            metrics = {
                "f1": f1_score(true_labels, pred_labels, zero_division=0),
                "precision": precision_score(true_labels, pred_labels, zero_division=0),
                "recall": recall_score(true_labels, pred_labels, zero_division=0),
            }

        return metrics

    @override
    def train_epoch(
        self,
        train_loader: DataLoader[Any],
        optimizer: torch.optim.Optimizer,
        criterion: nn.Module | None = None,
        epochs: int = 1,
    ) -> TrainingMetrics:
        if self.model is None:
            self.model = self.build_model()

        _ = self.model.to(self.device)
        _ = self.model.train()

        total_loss = 0.0
        num_examples = 0
        all_metrics: dict[str, list[float]] = {}

        print(f"[BERT] Starting training for {epochs} epoch(s) on device {self.device}")

        for epoch in range(epochs):
            print(f"[BERT] Epoch {epoch + 1}/{epochs}")
            batch_count = 0
            for batch in train_loader:
                batch_count += 1
                if batch_count % 10 == 0:
                    print(f"[BERT] Processing batch {batch_count}...")
                input_ids = batch["input_ids"].to(self.device)
                attention_mask = batch["attention_mask"].to(self.device)
                labels = batch["labels"].to(self.device)

                optimizer.zero_grad()

                outputs = self.model(
                    input_ids=input_ids,
                    attention_mask=attention_mask,
                    labels=labels,
                )

                loss = outputs.loss
                loss.backward()

                # Gradient clipping to prevent exploding gradients
                torch.nn.utils.clip_grad_norm_(self.model.parameters(), 1.0)

                optimizer.step()

                batch_size = len(labels)
                total_loss += loss.item() * batch_size
                num_examples += batch_size

                # Compute metrics
                batch_metrics = self.compute_metrics(
                    outputs.logits,
                    labels,
                    attention_mask,
                )
                for key, value in batch_metrics.items():
                    if key not in all_metrics:
                        all_metrics[key] = []
                    all_metrics[key].append(value)

        avg_loss = total_loss / num_examples if num_examples > 0 else 0.0

        avg_metrics = {
            key: sum(values) / len(values) if values else 0.0
            for key, values in all_metrics.items()
        }

        print(f"[BERT] Training finished! Processed {num_examples} examples")
        print(f"[BERT] Average loss: {avg_loss:.4f}")
        if avg_metrics:
            print(f"[BERT] Metrics: {avg_metrics}")

        return TrainingMetrics(
            loss=avg_loss,
            num_examples=num_examples,
            additional_metrics=avg_metrics,
        )

    @override
    def evaluate(
        self,
        eval_loader: DataLoader[Any],
        criterion: nn.Module | None = None,
    ) -> EvaluationMetrics:
        if self.model is None:
            self.model = self.build_model()

        _ = self.model.to(self.device)
        _ = self.model.eval()

        total_loss = 0.0
        num_examples = 0
        all_predictions = []
        all_labels = []

        with torch.no_grad():
            for batch in eval_loader:
                input_ids = batch["input_ids"].to(self.device)
                attention_mask = batch["attention_mask"].to(self.device)
                labels = batch["labels"].to(self.device)

                outputs = self.model(
                    input_ids=input_ids,
                    attention_mask=attention_mask,
                    labels=labels,
                )

                loss = outputs.loss
                batch_size = len(labels)
                total_loss += loss.item() * batch_size
                num_examples += batch_size

                # Collect predictions and labels for metrics
                predictions = torch.argmax(outputs.logits, dim=-1)

                for pred, true in zip(predictions, labels):
                    pred_seq = []
                    true_seq = []
                    for p, t in zip(pred, true):
                        if t != -100:
                            pred_seq.append(self.id2label[p.item()])
                            true_seq.append(self.id2label[t.item()])

                    if pred_seq:
                        all_predictions.append(pred_seq)
                        all_labels.append(true_seq)

        avg_loss = total_loss / num_examples if num_examples > 0 else 0.0

        # Calculate metrics using seqeval
        metrics = {}
        f1 = 0.0
        if all_predictions and all_labels:
            f1 = f1_score(all_labels, all_predictions, zero_division=0)
            metrics = {
                "f1": f1,
                "precision": precision_score(
                    all_labels, all_predictions, zero_division=0
                ),
                "recall": recall_score(all_labels, all_predictions, zero_division=0),
            }

        return EvaluationMetrics(
            loss=avg_loss,
            accuracy=f1,
            num_examples=num_examples,
            additional_metrics=metrics,
        )
