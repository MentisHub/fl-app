from abc import ABC, abstractmethod
from typing import Any
from dataclasses import dataclass

from datasets import Dataset
from torch.utils.data import DataLoader


@dataclass
class DatasetSplit:
    train: Dataset
    validation: Dataset
    test: Dataset


class BaseDataset(ABC):
    batch_size: int
    train_test_split: float
    random_seed: int

    def __init__(
        self,
        batch_size: int = 32,
        train_test_split: float = 0.2,
        random_seed: int = 42,
    ) -> None:
        self.batch_size = batch_size
        self.train_test_split = train_test_split
        self.random_seed = random_seed

    @abstractmethod
    def load_raw_data(self, partition_id: int, num_partitions: int) -> Dataset:
        pass

    @abstractmethod
    def apply_transforms(self, batch: dict[str, Any]) -> dict[str, Any]:
        pass

    def partition_dataset(
        self,
        dataset: Dataset,
        num_partitions: int,
    ) -> list[Dataset]:
        dataset = dataset.shuffle(seed=self.random_seed)

        total_size = len(dataset)
        partition_size = total_size // num_partitions

        partitions = []
        start_idx = 0

        for i in range(num_partitions):
            if i == num_partitions - 1:
                end_idx = total_size
            else:
                end_idx = start_idx + partition_size

            partition = dataset.select(range(start_idx, end_idx))
            partitions.append(partition)
            start_idx = end_idx

        return partitions

    def prepare_client_data(
        self,
        partition_id: int,
        num_partitions: int,
    ) -> DatasetSplit:
        partition = self.load_raw_data(partition_id, num_partitions)

        client_split = partition.train_test_split(
            test_size=self.train_test_split,
            seed=self.random_seed,
        )

        train_dataset = self._prepare_dataset(client_split["train"])
        val_dataset = self._prepare_dataset(client_split["test"])
        test_dataset = val_dataset

        return DatasetSplit(
            train=train_dataset,
            validation=val_dataset,
            test=test_dataset,
        )

    def _prepare_dataset(self, dataset: Dataset) -> Dataset:
        return dataset.with_transform(self.apply_transforms)

    def create_dataloaders(
        self,
        dataset_split: DatasetSplit,
        shuffle_train: bool = True,
    ) -> tuple[DataLoader[Any], DataLoader[Any], DataLoader[Any]]:
        train_loader = DataLoader(
            dataset_split.train,  # type: ignore[arg-type]
            batch_size=self.batch_size,
            shuffle=shuffle_train,
        )

        val_loader = DataLoader(
            dataset_split.validation,  # type: ignore[arg-type]
            batch_size=self.batch_size,
            shuffle=False,
        )

        test_loader = DataLoader(
            dataset_split.test,  # type: ignore[arg-type]
            batch_size=self.batch_size,
            shuffle=False,
        )

        return train_loader, val_loader, test_loader
