from flwr.common import MetricRecord
from flwr.common.typing import ConfigRecordValues, MetricRecordValues


def config_to_float(value: ConfigRecordValues) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (str, bytes)):
        try:
            return float(value)
        except (ValueError, TypeError):
            return 0.0
    return 0.0

def metric_to_float(value: MetricRecordValues) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if len(value) > 0:
        return float(value[0])
    return 0.0

def get_float_metric(metric_dict: MetricRecord, key: str) -> float:
    value = metric_dict.get(key, 0.0)
    return metric_to_float(value)
