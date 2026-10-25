"""Order-preserving de-duplication."""


def unique(xs):
    """The items of ``xs`` without repeats, first occurrence first."""
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out
