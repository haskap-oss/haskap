"""The fixed inputs the evaluator measures on (protected)."""


def inputs():
    return [[(i * 7919 + k) % 3001 for i in range(10000)] for k in range(3)]
