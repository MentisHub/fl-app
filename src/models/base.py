from abc import ABC, abstractmethod
from typing import Any
from dataclasses import dataclass

import torch
import torch.nn as nn
from torch.utils.data import DataLoader


@dataclass
class TrainingMetrics:
    loss: float
    num_examples: int
    additional_metrics: dict[str, float] | None = None


@dataclass
class EvaluationMetrics:
    loss: float
    accuracy: float
    num_examples: int
    additional_metrics: dict[str, float] | None = None


class BaseModel(ABC):
    device: str

    def __init__(
        self,
        device: str | None = None,
    ) -> None:
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model: nn.Module | None = None

    @abstractmethod
    def build_model(self) -> nn.Module:
        pass

    @abstractmethod
    def compute_metrics(
        self,
        outputs: torch.Tensor,
        labels: torch.Tensor,
    ) -> dict[str, float]:
        pass

    def train_epoch(
        self,
        train_loader: DataLoader[Any],
        optimizer: torch.optim.Optimizer,
        criterion: nn.Module | None = None,
        epochs: int = 1,
    ) -> TrainingMetrics:
        if self.model is None:
            self.model = self.build_model()

        if criterion is None:
            criterion = nn.CrossEntropyLoss()

        _ = self.model.to(self.device)
        _ = criterion.to(self.device)
        _ = self.model.train()

        total_loss = 0.0
        num_examples = 0
        all_metrics: dict[str, list[float]] = {}

        for _ in range(epochs):
            for batch in train_loader:
                images = batch["img"].to(self.device)
                labels = batch["label"].to(self.device)

                optimizer.zero_grad()
                outputs = self.model(images)
                loss = criterion(outputs, labels)
                loss.backward()
                optimizer.step()

                batch_size = len(labels)
                total_loss += loss.item() * batch_size
                num_examples += batch_size

                batch_metrics = self.compute_metrics(outputs, labels)
                for key, value in batch_metrics.items():
                    if key not in all_metrics:
                        all_metrics[key] = []
                    all_metrics[key].append(value)

        avg_loss = total_loss / num_examples if num_examples > 0 else 0.0

        avg_metrics = {
            key: sum(values) / len(values) if values else 0.0
            for key, values in all_metrics.items()
        }

        return TrainingMetrics(
            loss=avg_loss,
            num_examples=num_examples,
            additional_metrics=avg_metrics,
        )

    def evaluate(
        self,
        eval_loader: DataLoader[Any],
        criterion: nn.Module | None = None,
    ) -> EvaluationMetrics:
        if self.model is None:
            self.model = self.build_model()

        if criterion is None:
            criterion = nn.CrossEntropyLoss()

        _ = self.model.to(self.device)
        _ = criterion.to(self.device)
        _ = self.model.eval()

        total_loss = 0.0
        correct = 0
        num_examples = 0
        all_metrics: dict[str, list[float]] = {}

        with torch.no_grad():
            for batch in eval_loader:
                images = batch["img"].to(self.device)
                labels = batch["label"].to(self.device)

                outputs = self.model(images)
                loss = criterion(outputs, labels)

                batch_size = len(labels)
                total_loss += loss.item() * batch_size
                correct += (torch.max(outputs.data, 1)[1] == labels).sum().item()
                num_examples += batch_size

                batch_metrics = self.compute_metrics(outputs, labels)
                for key, value in batch_metrics.items():
                    if key not in all_metrics:
                        all_metrics[key] = []
                    all_metrics[key].append(value)

        avg_loss = total_loss / num_examples if num_examples > 0 else 0.0
        accuracy = correct / num_examples if num_examples > 0 else 0.0

        avg_metrics = {
            key: sum(values) / len(values) if values else 0.0
            for key, values in all_metrics.items()
        }

        return EvaluationMetrics(
            loss=avg_loss,
            accuracy=accuracy,
            num_examples=num_examples,
            additional_metrics=avg_metrics,
        )

    def get_parameters(self) -> list[torch.Tensor]:
        if self.model is None:
            self.model = self.build_model()

        return [param.detach().cpu() for param in self.model.parameters()]

    def set_parameters(self, parameters: list[torch.Tensor]) -> None:
        if self.model is None:
            self.model = self.build_model()

        params_dict = zip(self.model.parameters(), parameters)
        for param, new_param in params_dict:
            param.data = new_param.to(self.device)

    def save_model(self, path: str) -> None:
        if self.model is None:
            raise RuntimeError("Model not built. Call build_model() first.")

        torch.save(self.model.state_dict(), path)

    def load_model(self, path: str) -> None:
        if self.model is None:
            self.model = self.build_model()

        _ = self.model.load_state_dict(torch.load(path))
        _ = self.model.to(self.device)
