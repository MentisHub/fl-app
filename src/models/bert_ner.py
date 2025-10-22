from typing import Any, override
import time

import torch
import torch.nn as nn
from torch.utils.data import DataLoader
from transformers import AutoModelForTokenClassification
from seqeval.metrics import f1_score, precision_score, recall_score

from .base import BaseModel, TrainingMetrics, EvaluationMetrics
from src.utils.logger import get_logger
from src.utils import metrics as prom_metrics

logger = get_logger(__name__)


class BERTForNER(BaseModel):
    model_name: str
    num_labels: int
    label2id: dict[str, int]
    id2label: dict[int, str]
    node_id: str
    run_id: str

    def __init__(
        self,
        model_name: str,
        num_labels: int,
        node_id: str,
        label2id: dict[str, int],
        id2label: dict[int, str],
        device: str | None = None,
        run_id: str = "0",
    ) -> None:
        super().__init__(device=device)
        self.model_name = model_name
        self.num_labels = num_labels
        self.node_id = node_id
        self.run_id = run_id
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
                    pred_seq.append(self.id2label[int(p.item())])
                    true_seq.append(self.id2label[int(t.item())])

            if pred_seq:  # Only add non-empty sequences
                pred_labels.append(pred_seq)
                true_labels.append(true_seq)

        metrics: dict[str, float] = {}
        if pred_labels and true_labels:
            f1_val = f1_score(true_labels, pred_labels, average='micro', zero_division="0")
            precision_val = precision_score(true_labels, pred_labels, average='micro', zero_division="0")
            recall_val = recall_score(true_labels, pred_labels, average='micro', zero_division="0")

            metrics = {
                "f1": float(f1_val) if not isinstance(f1_val, list) else float(f1_val[0]) if f1_val else 0.0,
                "precision": float(precision_val) if not isinstance(precision_val, list) else float(precision_val[0]) if precision_val else 0.0,
                "recall": float(recall_val) if not isinstance(recall_val, list) else float(recall_val[0]) if recall_val else 0.0,
            }

        return metrics

    @override
    def train_epoch(
        self,
        train_loader: DataLoader[Any],
        optimizer: torch.optim.Optimizer,
        criterion: nn.Module | None = None,
        epochs: int = 1,
        max_batches: int | None = None,
    ) -> TrainingMetrics:
        if self.model is None:
            logger.debug("Building model for training")
            self.model = self.build_model()

        _ = self.model.to(self.device)
        _ = self.model.train()

        total_loss = 0.0
        num_examples = 0
        all_metrics: dict[str, list[float]] = {}

        logger.info(f"Starting training: {epochs} epoch(s) on {self.device}")

        prom_metrics.client_total_epochs.labels(run_id=self.run_id, client_id=self.node_id).set(
            epochs
        )
        
        total_batches = max_batches if max_batches else len(train_loader)
        prom_metrics.client_total_batches.labels(
            run_id=self.run_id, client_id=self.node_id, phase="train"
        ).set(total_batches)

        for epoch in range(epochs):
            logger.info(f"Epoch {epoch + 1}/{epochs}")
            batch_count = 0
            epoch_loss = 0.0

            prom_metrics.client_current_epoch.labels(run_id=self.run_id, client_id=self.node_id).set(
                epoch + 1
            )

            for batch in train_loader:
                batch_count += 1

                prom_metrics.client_current_batch.labels(
                    run_id=self.run_id, client_id=self.node_id, phase="train"
                ).set(batch_count)
                
                if max_batches and batch_count >= max_batches:
                    logger.info(f"Reached max_batches limit: {max_batches}")
                    break

                if batch_count % 10 == 0:
                    logger.debug(f"Processing batch {batch_count}/{len(train_loader)}")

                input_ids = batch["input_ids"].to(self.device)
                attention_mask = batch["attention_mask"].to(self.device)
                labels = batch["labels"].to(self.device)

                optimizer.zero_grad()

                outputs = self.model(
                    input_ids=input_ids,
                    attention_mask=attention_mask,
                    labels=labels,
                )

                batch_start_time = time.time()

                loss = outputs.loss
                loss.backward()

                torch.nn.utils.clip_grad_norm_(self.model.parameters(), 1.0)

                optimizer.step()

                batch_size = len(labels)
                batch_loss = loss.item()
                total_loss += batch_loss * batch_size
                epoch_loss += batch_loss * batch_size
                num_examples += batch_size

                batch_metrics = self.compute_metrics(
                    outputs.logits,
                    labels,
                    attention_mask,
                )
                for key, value in batch_metrics.items():
                    if key not in all_metrics:
                        all_metrics[key] = []
                    all_metrics[key].append(value)

                batch_duration = time.time() - batch_start_time
                prom_metrics.client_batch_duration_seconds.labels(
                    run_id=self.run_id, client_id=self.node_id, phase="train"
                ).observe(batch_duration)

            avg_epoch_loss = (
                epoch_loss / len(train_loader.dataset) # type: ignore[arg-type]
                if len(train_loader.dataset) > 0 # type: ignore[arg-type]
                else 0.0
            )
            logger.info(
                f"Epoch {epoch + 1} completed - Average loss: {avg_epoch_loss:.4f}"
            )

        avg_loss = total_loss / num_examples if num_examples > 0 else 0.0

        avg_metrics = {
            key: sum(values) / len(values) if values else 0.0
            for key, values in all_metrics.items()
        }

        logger.info(f"Training finished - Processed {num_examples} examples")
        logger.info(f"Final average loss: {avg_loss:.4f}")
        if avg_metrics:
            for key, value in avg_metrics.items():
                logger.info(f"{key}: {value:.4f}")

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
            logger.debug("Building model for evaluation")
            self.model = self.build_model()

        _ = self.model.to(self.device)
        _ = self.model.eval()

        total_loss = 0.0
        num_examples = 0
        all_predictions = []
        all_labels = []

        logger.info(f"Starting evaluation on {self.device}")
        logger.debug(f"Evaluation batches: {len(eval_loader)}")

        prom_metrics.client_total_batches.labels(
            run_id=self.run_id, client_id=self.node_id, phase="eval"
        ).set(len(eval_loader))

        with torch.no_grad():
            batch_count = 0
            for batch in eval_loader:
                batch_count += 1

                prom_metrics.client_current_batch.labels(
                    run_id=self.run_id, client_id=self.node_id, phase="eval"
                ).set(batch_count)

                if batch_count % 10 == 0:
                    logger.debug(f"Evaluating batch {batch_count}/{len(eval_loader)}")

                input_ids = batch["input_ids"].to(self.device)
                attention_mask = batch["attention_mask"].to(self.device)
                labels = batch["labels"].to(self.device)

                outputs = self.model(
                    input_ids=input_ids,
                    attention_mask=attention_mask,
                    labels=labels,
                )

                batch_start_time = time.time()

                loss = outputs.loss
                batch_size = len(labels)
                total_loss += loss.item() * batch_size
                num_examples += batch_size

                predictions = torch.argmax(outputs.logits, dim=-1)

                for pred, true in zip(predictions, labels):
                    pred_seq = []
                    true_seq = []
                    for p, t in zip(pred, true):
                        if t != -100:
                            pred_seq.append(self.id2label[int(p.item())])
                            true_seq.append(self.id2label[int(t.item())])

                    if pred_seq:
                        all_predictions.append(pred_seq)
                        all_labels.append(true_seq)

                batch_duration = time.time() - batch_start_time
                prom_metrics.client_batch_duration_seconds.labels(
                    run_id=self.run_id, client_id=self.node_id, phase="eval"
                ).observe(batch_duration)

        avg_loss = total_loss / num_examples if num_examples > 0 else 0.0

        # Calculate metrics using seqeval
        metrics: dict[str, float] = {}
        f1 = 0.0
        if all_predictions and all_labels:
            logger.debug("Calculating NER metrics with seqeval")

            f1_val = f1_score(all_labels, all_predictions, average='micro', zero_division="0")
            precision_val = precision_score(all_labels, all_predictions, average='micro', zero_division="0")
            recall_val = recall_score(all_labels, all_predictions, average='micro', zero_division="0")

            f1 = float(f1_val) if not isinstance(f1_val, list) else float(f1_val[0]) if f1_val else 0.0
            precision = float(precision_val) if not isinstance(precision_val, list) else float(precision_val[0]) if precision_val else 0.0
            recall = float(recall_val) if not isinstance(recall_val, list) else float(recall_val[0]) if recall_val else 0.0

            metrics = {
                "f1": f1,
                "precision": precision,
                "recall": recall,
            }

            logger.info(
                f"Evaluation metrics - F1: {f1:.4f}, Precision: {precision:.4f}, Recall: {recall:.4f}"
            )
        else:
            logger.warning("No valid predictions for metric calculation")

        logger.info(
            f"Evaluation finished - Loss: {avg_loss:.4f}, Examples: {num_examples}"
        )

        return EvaluationMetrics(
            loss=avg_loss,
            accuracy=f1,
            num_examples=num_examples,
            additional_metrics=metrics if metrics else None,
        )
