from typing import Any, override
import urllib.request

from datasets import Dataset
from transformers import PreTrainedTokenizer

from .base import BaseDataset
from src.utils.logger import get_logger

logger = get_logger(__name__)


class LeNERDataset(BaseDataset):
    LABEL_LIST: list[str] = [
        "O",
        "B-ORGANIZACAO",
        "I-ORGANIZACAO",
        "B-PESSOA",
        "I-PESSOA",
        "B-TEMPO",
        "I-TEMPO",
        "B-LOCAL",
        "I-LOCAL",
        "B-LEGISLACAO",
        "I-LEGISLACAO",
        "B-JURISPRUDENCIA",
        "I-JURISPRUDENCIA",
    ]

    BASE_URL: str = "https://raw.githubusercontent.com/peluz/lener-br/master/leNER-Br"
    TRAIN_URL: str = f"{BASE_URL}/train/train.conll"
    TEST_URL: str = f"{BASE_URL}/test/test.conll"

    _full_dataset: Dataset | None = None
    _tokenizer: PreTrainedTokenizer
    _max_length: int

    def __init__(
        self,
        tokenizer: PreTrainedTokenizer,
        max_length: int = 512,
        batch_size: int = 16,
        train_test_split: float = 0.2,
        random_seed: int = 42,
    ) -> None:
        super().__init__(
            batch_size=batch_size,
            train_test_split=train_test_split,
            random_seed=random_seed,
        )
        self._tokenizer = tokenizer
        self._max_length = max_length

    @property
    def label2id(self) -> dict[str, int]:
        return {label: idx for idx, label in enumerate(self.LABEL_LIST)}

    @property
    def id2label(self) -> dict[int, str]:
        return {idx: label for idx, label in enumerate(self.LABEL_LIST)}

    @property
    def num_labels(self) -> int:
        return len(self.LABEL_LIST)

    @override
    def load_raw_data(self, partition_id: int, num_partitions: int) -> Dataset:
        if self._full_dataset is None:
            logger.info("Loading LeNER-BR dataset from GitHub...")
            logger.debug(f"Fetching from: {self.TRAIN_URL}")
            train_data = self._parse_conll_file(self.TRAIN_URL)
            self._full_dataset = Dataset.from_dict(train_data)
            logger.info(f"Loaded {len(self._full_dataset)} training examples")
        else:
            logger.debug("Using cached dataset")

        logger.debug(f"Creating partition {partition_id}/{num_partitions}")
        partitions = self.partition_dataset(self._full_dataset, num_partitions)
        partition_size = len(partitions[partition_id])
        logger.info(f"Partition {partition_id} contains {partition_size} examples")
        return partitions[partition_id]

    def load_test_data(self) -> Dataset:
        logger.info("Loading LeNER-BR test dataset...")
        logger.debug(f"Fetching from: {self.TEST_URL}")
        test_data = self._parse_conll_file(self.TEST_URL)
        test_dataset = Dataset.from_dict(test_data)
        logger.info(f"Loaded {len(test_dataset)} test examples")

        return test_dataset

    def _prepare_dataset(self, dataset: Dataset) -> Dataset:
        logger.debug(
            f"Tokenizing {len(dataset)} examples (max_length={self._max_length})"
        )
        processed = dataset.map(
            self.apply_transforms,
            batched=True,
            remove_columns=dataset.column_names,
            desc="Tokenizing dataset",
        )

        processed.set_format(
            type="torch", columns=["input_ids", "attention_mask", "labels"]
        )
        logger.debug("Dataset tokenization completed")
        return processed

    def _parse_conll_file(self, url: str) -> dict[str, list]:
        logger.debug(f"Downloading CoNLL file from URL")
        with urllib.request.urlopen(url) as response:
            content = response.read().decode("utf-8")

        logger.debug("Parsing CoNLL format")
        tokens_list = []
        ner_tags_list = []
        current_tokens = []
        current_tags = []

        for line in content.split("\n"):
            line = line.strip()

            if line == "":
                # Empty line indicates end of sentence
                if current_tokens:
                    tokens_list.append(current_tokens)
                    ner_tags_list.append(current_tags)
                    current_tokens = []
                    current_tags = []
            else:
                # Split by whitespace
                parts = line.split()
                if len(parts) >= 2:
                    token = parts[0]
                    tag = parts[1]

                    current_tokens.append(token)
                    # Convert tag to ID
                    tag_id = self.label2id.get(tag, self.label2id["O"])
                    current_tags.append(tag_id)

        if current_tokens:
            tokens_list.append(current_tokens)
            ner_tags_list.append(current_tags)

        logger.debug(f"Parsed {len(tokens_list)} sentences from CoNLL file")

        return {
            "tokens": tokens_list,
            "ner_tags": ner_tags_list,
        }

    @override
    def apply_transforms(self, batch: dict[str, Any]) -> dict[str, Any]:
        tokenized_inputs = self._tokenizer(
            batch["tokens"],
            truncation=True,
            padding="max_length",
            max_length=self._max_length,
            is_split_into_words=True,
            return_tensors=None,
        )

        all_labels = []
        for i, labels in enumerate(batch["ner_tags"]):
            word_ids = tokenized_inputs.word_ids(i)
            aligned_labels = self._align_labels_with_tokens(labels, word_ids)
            all_labels.append(aligned_labels)

        return {
            "input_ids": tokenized_inputs["input_ids"],
            "attention_mask": tokenized_inputs["attention_mask"],
            "labels": all_labels,
        }

    def _align_labels_with_tokens(
        self,
        labels: list[int],
        word_ids: list[int | None],
    ) -> list[int]:
        new_labels = []
        current_word = None

        for word_id in word_ids:
            if word_id is None:
                # Special tokens get -100 (ignored in loss calculation)
                new_labels.append(-100)
            elif word_id != current_word:
                # First token of a word gets the original label
                current_word = word_id
                new_labels.append(labels[word_id])
            else:
                # Continuation tokens get -100 (only label first subword)
                new_labels.append(-100)

        return new_labels
