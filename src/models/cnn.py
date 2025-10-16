from typing import override

import torch
import torch.nn as nn

from .base import BaseModel


class Net(nn.Module):
    def __init__(self, num_classes: int) -> None:
        super(Net, self).__init__()
        self.conv1 = nn.Conv2d(3, 6, 5)
        self.pool = nn.MaxPool2d(2, 2)
        self.conv2 = nn.Conv2d(6, 16, 5)
        self.fc1 = nn.Linear(16 * 5 * 5, 120)
        self.fc2 = nn.Linear(120, 84)
        self.fc3 = nn.Linear(84, num_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.pool(torch.relu(self.conv1(x)))
        x = self.pool(torch.relu(self.conv2(x)))
        x = x.view(-1, 16 * 5 * 5)
        x = torch.relu(self.fc1(x))
        x = torch.relu(self.fc2(x))
        return self.fc3(x)


class CNNModel(BaseModel):
    def __init__(
        self,
        num_classes: int = 10,
        device: str | None = None,
    ) -> None:
        super().__init__(device=device)
        self.num_classes = num_classes

    @override
    def build_model(self) -> nn.Module:
        return Net(self.num_classes)

    @override
    def compute_metrics(
        self,
        outputs: torch.Tensor,
        labels: torch.Tensor,
    ) -> dict[str, float]:
        predictions = torch.max(outputs.data, 1)[1]
        correct = (predictions == labels).sum().item()
        accuracy = correct / len(labels)

        return {
            "accuracy": accuracy,
        }
