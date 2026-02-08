import os
from pathlib import Path

from torch.cuda import is_available

NUM_CLIENTS = 2
NUM_EPOCHS = 1
BATCH_SIZE = 32
DEVICE = "cuda" if is_available() else "cpu"

OTEL_EXPORTER_OTLP_ENDPOINT = os.environ.get(
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "localhost:4317"
)
