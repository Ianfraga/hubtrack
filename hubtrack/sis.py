"""SIS simulation from the paper, adapted to the graph of a single project.

Same as the paper: reversed propagation graph, λc = <l>/<kl>, γ = 0.05, β = 2·λc·γ, T = 200 steps,
ρs = mean over the second half, Monte Carlo replicas.

What changes, and why: a project's dependencies form an (almost) acyclic graph. There, pure SIS
always dies out for any β, so ρs would reach zero without fixing anything. Here an unfixed
vulnerable library is a permanent source: it stays vulnerable until it is upgraded.

Two modes for a fixed library:
  blocks=True   it leaves the network, like the paper's immunization (default)
  blocks=False  it stops being a source, but still relays risk from vulnerable libraries below it

The paper removes any node; here only vulnerable libraries can be fixed, so each strategy orders those.
Its four strategies are compared: A optimal (k_in × k_out), B random, C combined and D acquaintance.
"""
from __future__ import annotations

import networkx as nx
import numpy as np

from .network import DEFAULT, STRATEGIES, exposed, rank, threshold

GAMMA = 0.05
STEPS = 200
RUNS = 50
POINTS = 8
SHUFFLES = 8  # orders drawn for each strategy that involves chance


def prevalence(graph: nx.DiGraph, sources, patched, beta: float, blocks: bool, rng, runs: int = RUNS) -> float:
    """ρs: mean fraction of affected nodes at steady state, over all nodes in the graph."""
    total = graph.number_of_nodes()
    patched = set(patched)
    active = [s for s in sources if s not in patched]
    if not active:
        return 0.0
    if blocks:
        graph = graph.subgraph([n for n in graph if n not in patched])
    # Only what the sources can reach may become infected, which cuts the work a lot.
    nodes = sorted(exposed(graph, active))
    index = {n: i for i, n in enumerate(nodes)}
    pairs = sorted((index[b], index[a]) for a, b in graph.subgraph(nodes).edges)
    fixed = np.zeros(len(nodes), dtype=bool)
    fixed[[index[s] for s in active]] = True
    if not pairs:
        return len(active) / total
    target = np.array([p[0] for p in pairs])
    source = np.array([p[1] for p in pairs])
    heads, starts = np.unique(target, return_index=True)

    state = np.tile(fixed, (runs, 1))
    log_miss = np.log1p(-min(beta, 0.999))
    acc = 0.0
    for step in range(STEPS):
        pressure = np.add.reduceat(state[:, source].astype(np.float32), starts, axis=1)
        chance = np.zeros((runs, len(nodes)), dtype=np.float32)
        chance[:, heads] = -np.expm1(pressure * log_miss)
        draw = rng.random((runs, len(nodes)), dtype=np.float32)
        state = np.where(state, draw >= GAMMA, draw < chance) | fixed
        if step >= STEPS // 2:
            acc += state.mean()
    return acc / (STEPS - STEPS // 2) * len(nodes) / total


def combined_order(graph: nx.DiGraph, ids: list[str], rng) -> list[str]:
    """C: libraries above the 90th percentile in both k_in and k_out, then the others at random."""
    k_in, k_out = dict(graph.in_degree()), dict(graph.out_degree())
    cut_in, cut_out = np.percentile(list(k_in.values()), 90), np.percentile(list(k_out.values()), 90)
    mixed = [str(i) for i in rng.permutation(ids)]
    return sorted(mixed, key=lambda i: not (k_in[i] > cut_in and k_out[i] > cut_out))


def acquaintance_order(graph: nx.DiGraph, ids: list[str], rng) -> list[str]:
    """D: draws a library, then one of its neighbors in either direction, and fixes that neighbor."""
    neighbors = [sorted({*graph.predecessors(n), *graph.successors(n)}) for n in graph]
    wanted, order = set(ids), {}
    for start in rng.integers(len(neighbors), size=20 * len(neighbors)):
        if neighbors[start]:
            pick = neighbors[start][rng.integers(len(neighbors[start]))]
            if pick in wanted:
                order.setdefault(pick)
    return [*order, *(str(i) for i in rng.permutation(ids) if i not in order)]


def compare_strategies(graph: nx.DiGraph, vulnerable: list[dict], blocks: bool) -> dict:
    """ρs/ρ0 as more libraries are fixed, one curve per strategy."""
    critical = threshold(graph)
    beta = min(0.95, 2 * critical * GAMMA) if critical else 0.1
    ids = [n["id"] for n in vulnerable]
    count = len(ids)
    xs = sorted({round(x) for x in np.linspace(0, count, min(count, POINTS) + 1)} | {min(1, count)})
    rng = np.random.default_rng(7)
    base = prevalence(graph, ids, [], beta, blocks, rng)

    def value(order, k):
        return prevalence(graph, ids, order[:k], beta, blocks, rng) / base if base else 0.0

    draws = {
        "random": ("Random", lambda: [str(i) for i in rng.permutation(ids)]),
        "combined": ("Combined (90th percentile)", lambda: combined_order(graph, ids, rng)),
        "acquaintance": ("Acquaintance", lambda: acquaintance_order(graph, ids, rng)),
    }
    curves = []
    for key, label in STRATEGIES.items():
        order = [n["id"] for n in rank(vulnerable, key)]
        curves.append({"key": key, "label": label, "paper": key == DEFAULT, "values": [1.0 if x == 0 else value(order, x) for x in xs]})
    for key, (label, draw) in draws.items():
        orders = [draw() for _ in range(SHUFFLES)]
        curves.append({"key": key, "label": label, "paper": True,
                       "values": [1.0 if x == 0 else float(np.mean([value(o, x) for o in orders])) for x in xs]})
    for curve in curves:  # area under the curve: lower = risk drops sooner
        curve["area"] = float(np.trapezoid(curve["values"], xs) / count) if count else 0.0
    return {"x": xs, "curves": curves, "threshold": critical, "beta": beta, "gamma": GAMMA,
            "base": base, "runs": RUNS, "steps": STEPS, "blocks": blocks}
