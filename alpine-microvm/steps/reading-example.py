#!/usr/bin/env python3
"""reading-example — what a capture and two questions about it look like, with no machine.

THIS FILE IS DOCUMENTATION, NOT A LEG, AND THAT IS WHY IT IS A FUNCTION. The walk has no `needs:`, no
`disk:` and no `boot:` - nothing in this repository has ever executed it. A script that booted a
machine to demonstrate two lines of API would be a machine started for nothing.

WHAT IT TEACHES, AND WHY IT IS SHORTER THAN THE WALK

    THE WALK'S NAMED RECTANGLES BECOME ARITHMETIC. `rect middle` and `rect "bottom 4.5%"` were the
    walkthrough language's own vocabulary; there is no Python equivalent, so they are two computed
    tuples with a comment saying which fraction of the screen each is. That is the whole argument for
    this migration in one file: a rectangle a reader can see, instead of a word a reader must look up.

    AND `check mode: text` IS `says()`. The engine carried a thousand lines of rectangle arithmetic and
    word matching for what fits in one call.
"""

from __future__ import annotations

import asyncio

# THE SCREEN THE WALK DECLARED.
SCREEN = (1920, 1080)


def middle_of(width: int, height: int) -> tuple[int, int, int, int]:
    """`rect middle` - the central third, where a page's own heading sits."""
    return (width // 3, height // 3, width * 2 // 3, height * 2 // 3)


def bottom_band(width: int, height: int, fraction: float = 0.045) -> tuple[int, int, int, int]:
    """`rect "bottom 4.5%"` - the bottom strip, where a toolbar sits."""
    top = int(height * (1.0 - fraction))
    return (0, top, width, height)


async def demonstrate(vm, width: int = 1920, height: int = 1080) -> None:
    """ONE capture, TWO questions about it - which is what the walk's three steps meant.

    NOT CALLED BY ANY WORKFLOW. It is what a person reads when they want to know how a `check:`
    became an `assert`, and calling it against any live machine prints what it found.
    """
    frame = await vm.screenshot()

    middle = middle_of(width, height)
    says = await asyncio.to_thread(frame.says, ["install"], middle)
    print("  middle %r says 'install': %s" % (middle, says))
    print("    text: %r" % (await asyncio.to_thread(frame.text_in, middle))[:120])

    band = bottom_band(width, height)
    mean = await asyncio.to_thread(frame.mean_brightness, band)
    print("  bottom band %r mean brightness: %.1f (the walk asserted 0..255)" % (band, mean))

    # THE WALK'S ASSERTIONS, IN THE SAME ORDER, SO A READER CAN COMPARE.
    assert says, "the middle of the screen does not say 'install'"
    assert 0 <= mean <= 255, "mean brightness %.1f is outside [0, 255]" % mean


# THERE IS NO `run(vm, work)`: this is not a leg, and a runner that called one would boot a machine for
# it. `demonstrate` is the function, and a person calls it against a machine they own.
if __name__ == "__main__":
    print(__doc__)
    print("middle of 1920x1080:", middle_of(*SCREEN))
    print("bottom 4.5%% of 1920x1080:", bottom_band(*SCREEN))