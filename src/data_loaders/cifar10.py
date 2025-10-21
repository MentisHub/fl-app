from typing import Any, override

from datasets import Dataset, load_dataset
from torchvision.transforms import Compose, Normalize, ToTensor

from .base import BaseDataset


class CIFAR10Dataset(BaseDataset):
    _full_dataset: Dataset | None = None

    def __init__(
        self,
        batch_size: int = 32,
        train_test_split: float = 0.2,
        random_seed: int = 42,
    ) -> None:
        super().__init__(
            batch_size=batch_size,
            train_test_split=train_test_split,
            random_seed=random_seed,
        )
        self._transforms = Compose(
            [ToTensor(), Normalize((0.5, 0.5, 0.5), (0.5, 0.5, 0.5))]
        )

    @override
    def load_raw_data(self, partition_id: int, num_partitions: int) -> Dataset:
        if self._full_dataset is None:
            dataset_dict = load_dataset("uoft-cs/cifar10", split="train")
            assert isinstance(dataset_dict, Dataset), "Expected Dataset from load_dataset"
            self._full_dataset = dataset_dict

        assert self._full_dataset is not None, "Dataset should be loaded"
        partitions = self.partition_dataset(self._full_dataset, num_partitions)
        return partitions[partition_id]

    @override
    def apply_transforms(self, batch: dict[str, Any]) -> dict[str, Any]:
        batch["img"] = [self._transforms(img) for img in batch["img"]]
        return batch
