"""Measure unobstructed axis-aligned squares inside a rectangular room, in metres."""
import argparse
import json
import math
from pathlib import Path


def rectangle(values):
    if (len(values) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)
            or values[0] >= values[2] or values[1] >= values[3]):
        raise ValueError('expected a finite non-empty [xmin, ymin, xmax, ymax] rectangle')
    return values


def measure(plan):
    left, bottom, right, top = rectangle(plan['bounds'])
    obstacles = []
    for value in plan['furniture'].values():
        x0, y0, x1, y1 = rectangle(value)
        if x0 < right and x1 > left and y0 < top and y1 > bottom:
            obstacles.append((x0, y0, x1, y1))

    def side(x, y):
        limit = min(right - x, top - y)
        for x0, y0, x1, y1 in obstacles:
            if x < x1 and y < y1:
                limit = min(limit, max(0, x0 - x, y0 - y))
        return limit

    # Slide a maximal square left and down until its sides touch walls or furniture.
    xs = sorted({left, *(x1 for _, _, x1, _ in obstacles if left < x1 < right)})
    ys = sorted({bottom, *(y1 for _, _, _, y1 in obstacles if bottom < y1 < top)})
    origin = max(((x, y) for x in xs for y in ys), key=lambda point: side(*point))
    return {'originXY': list(origin), 'largestSideM': side(*origin), 'southwestSideM': side(left, bottom)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plans', type=Path)
    cases = json.loads(parser.parse_args().plans.read_text())
    print(json.dumps({k: {stage: measure(plan) for stage, plan in pair.items()}
                      for k, pair in cases.items()}, indent=2, allow_nan=False))
