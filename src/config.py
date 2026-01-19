from torch.cuda import is_available

NUM_CLIENTS = 2
NUM_EPOCHS = 1
BATCH_SIZE = 32
DEVICE = "cuda" if is_available() else "cpu"
