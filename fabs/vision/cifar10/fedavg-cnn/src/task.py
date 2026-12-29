import random
import torch
import torch.nn as nn
import torch.nn.functional as F
from flwr_datasets import FederatedDataset
from flwr_datasets.partitioner import DirichletPartitioner
from torch import Tensor
from torch.cuda import is_available
from torch.utils.data import DataLoader
from torchvision.transforms import (
    ColorJitter,
    Compose,
    Normalize,
    RandomHorizontalFlip,
    RandomRotation,
    ToTensor,
)

from .telemetry import (
    MetricsTimer,
    client_batch_duration,
    client_current_batch,
    client_current_epoch,
)

DEVICE: str = "cuda" if is_available() else "cpu"


class Net(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.conv1 = nn.Conv2d(3, 32, 3, padding=1)
        self.conv2 = nn.Conv2d(32, 64, 3, padding=1)
        self.conv3 = nn.Conv2d(64, 128, 3, padding=1)
        self.pool = nn.MaxPool2d(2, 2)
        self.dropout = nn.Dropout(0.25)
        self.dropout_fc = nn.Dropout(0.5)
        self.adaptive_pool = nn.AdaptiveAvgPool2d((4, 4))
        self.fc1 = nn.Linear(128 * 4 * 4, 256)
        self.fc2 = nn.Linear(256, 10)

    def forward(self, x: Tensor) -> Tensor:
        x = self.pool(F.relu(self.conv1(x)))
        x = self.dropout(x)
        x = self.pool(F.relu(self.conv2(x)))
        x = self.dropout(x)
        x = self.pool(F.relu(self.conv3(x)))
        x = self.dropout(x)
        x = self.adaptive_pool(x)
        x = x.view(-1, 128 * 4 * 4)
        x = F.relu(self.fc1(x))
        x = self.dropout_fc(x)
        return self.fc2(x)


def train(net: Net, trainloader: DataLoader, epochs: int) -> tuple[float, float]:
    criterion = nn.CrossEntropyLoss()
    optimizer = torch.optim.Adam(net.parameters(), lr=0.001, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.StepLR(optimizer, step_size=1, gamma=0.9)
    net.train()

    final_loss, final_accuracy = 0.0, 0.0
    for epoch in range(epochs):
        client_current_epoch.set(epoch + 1)
        correct, total, epoch_loss = 0, 0, 0.0

        for batch_idx, batch in enumerate(trainloader):
            client_current_batch.set(batch_idx + 1)
            with MetricsTimer(client_batch_duration):
                images: Tensor = batch["img"].to(DEVICE)
                labels: Tensor = batch["label"].to(DEVICE)
                optimizer.zero_grad()
                outputs = net(images)
                loss = criterion(outputs, labels)
                loss.backward()
                optimizer.step()

            epoch_loss += loss.item()
            total += labels.size(0)
            correct += (torch.max(outputs.data, 1)[1] == labels).sum().item()

        epoch_loss /= len(trainloader)
        epoch_acc = correct / total
        final_loss, final_accuracy = epoch_loss, epoch_acc
        print(f"Epoch {epoch + 1}: loss={epoch_loss:.4f}, acc={epoch_acc:.4f}")
        scheduler.step()

    return final_loss, final_accuracy


def test(net: Net, testloader: DataLoader) -> tuple[float, float]:
    criterion = nn.CrossEntropyLoss()
    correct, total, loss = 0, 0, 0.0
    net.eval()
    with torch.no_grad():
        for batch in testloader:
            images: Tensor = batch["img"].to(DEVICE)
            labels: Tensor = batch["label"].to(DEVICE)
            outputs = net(images)
            loss += criterion(outputs, labels).item()
            _, predicted = torch.max(outputs.data, 1)
            total += labels.size(0)
            correct += (predicted == labels).sum().item()
    loss /= len(testloader)
    return loss, correct / total


_fds: FederatedDataset | None = None

_TRAIN_TRANSFORMS = Compose(
    [
        RandomHorizontalFlip(p=0.5),
        RandomRotation(10),
        ColorJitter(brightness=0.2, contrast=0.2, saturation=0.2, hue=0.1),
        ToTensor(),
        Normalize((0.4914, 0.4822, 0.4465), (0.2023, 0.1994, 0.2010)),
    ]
)

_TEST_TRANSFORMS = Compose(
    [
        ToTensor(),
        Normalize((0.4914, 0.4822, 0.4465), (0.2023, 0.1994, 0.2010)),
    ]
)


def load_data(
    partition_id: int,
    num_clients: int,
    batch_size: int,
    dataset: str = "cifar10",
    partition_alpha: float = 0.5,
    corrupt: bool = False,
    corrupt_label_fraction: float = 1.0,
    seed: int = 42,
) -> tuple[DataLoader, DataLoader]:
    global _fds
    if _fds is None:
        if dataset not in ("cifar10", "uoft-cs/cifar10"):
            raise ValueError("dataset must be cifar10")
        if partition_alpha <= 0:
            raise ValueError("partition-alpha must be greater than zero")
        partitioner = DirichletPartitioner(
            num_partitions=num_clients,
            partition_by="label",
            alpha=partition_alpha,
            min_partition_size=10,
            self_balancing=True,
            seed=42,
        )
        # Newer `huggingface_hub` releases require a namespaced repository id.
        hf_dataset = "uoft-cs/cifar10" if dataset == "cifar10" else dataset
        _fds = FederatedDataset(dataset=hf_dataset, partitioners={"train": partitioner})

    partition = _fds.load_partition(partition_id)
    split = partition.train_test_split(test_size=0.2, seed=42)

    label_rng = random.Random(seed + partition_id)

    def _corrupt_transform(b: dict) -> dict:
        return {
            **b,
            "img": [_TRAIN_TRANSFORMS(img) for img in b["img"]],
            "label": [
                (
                    (label + 1) % 10
                    if label_rng.random() < corrupt_label_fraction
                    else label
                )
                for label in b["label"]
            ],
        }

    train_transform = (
        _corrupt_transform
        if corrupt
        else (lambda b: {**b, "img": [_TRAIN_TRANSFORMS(img) for img in b["img"]]})
    )
    train_data = split["train"].with_transform(train_transform)
    val_data = split["test"].with_transform(
        lambda b: {**b, "img": [_TEST_TRANSFORMS(img) for img in b["img"]]}
    )

    return (
        DataLoader(
            train_data,
            batch_size=batch_size,
            shuffle=True,
            generator=torch.Generator().manual_seed(seed + partition_id),
        ),
        DataLoader(val_data, batch_size=batch_size),
    )
