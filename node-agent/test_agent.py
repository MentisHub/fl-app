"""Smoke test for host readers: no OTLP export, no network."""

import agent


def test_readers_return_plausible_shapes():
    cpu = agent._read_cpu()
    assert cpu is None or (cpu[0] >= 0 and cpu[1] >= 0)
    mem = agent._read_memory()
    assert mem is None or (mem[0] >= 0 and mem[1] > 0)
    net = agent._read_network()
    assert net is None or net["rx_bytes"] >= 0
    disk = agent._read_disk("/")
    assert disk is not None and disk[0] >= 0 and disk[1] > 0
    gpus = agent._read_gpu()
    assert isinstance(gpus, list)
