from collections import OrderedDict

import torch
from flwr.app import ArrayRecord, ConfigRecord, Context
from flwr.serverapp import Grid, ServerApp
from flwr.serverapp.strategy import FedAvg
from transformers import AutoTokenizer

from src.models.bert_ner import BERTForNER
from src.data_loaders.lener import LeNERDataset

app = ServerApp()


@app.main()
def main(grid: Grid, context: Context) -> None:
    fraction_train = float(context.run_config["fraction-train"])
    num_rounds = int(context.run_config["num-server-rounds"])
    lr = float(context.run_config["lr"])

    model_name = "neuralmind/bert-base-portuguese-cased"
    tokenizer = AutoTokenizer.from_pretrained(model_name)

    dataset = LeNERDataset(
        tokenizer=tokenizer,
        max_length=128,
        batch_size=4,
        train_test_split=0.2,
        random_seed=42,
    )

    model_wrapper = BERTForNER(
        model_name=model_name,
        num_labels=dataset.num_labels,
        label2id=dataset.label2id,
        id2label=dataset.id2label,
    )
    global_model = model_wrapper.build_model()

    model_state = OrderedDict(global_model.state_dict())
    arrays = ArrayRecord(model_state)

    strategy = FedAvg(fraction_train=fraction_train)

    result = strategy.start(
        grid=grid,
        initial_arrays=arrays,
        train_config=ConfigRecord({"lr": lr}),
        num_rounds=num_rounds,
    )

    print("\nSaving final model to disk...")
    state_dict = result.arrays.to_torch_state_dict()
    torch.save(state_dict, "final_model.pt")
