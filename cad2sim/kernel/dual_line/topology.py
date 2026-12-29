"""Pure stateless geometry and conveyor capacity helpers for dual-line layouts."""

from __future__ import annotations
import math


def staging_path(side, layout):
    rear, release = layout["staging_x"][side]
    y = layout["line_y"][side]
    return ((rear, y), (release, y))


def main_path(side, robot, layout):
    """From the release point at the end of the outfeed section to the branch inlet."""
    release = layout["staging_x"][side][1]
    y = layout["line_y"][side]
    x = layout["branch_x"][side][robot]
    return ((release, y), (x, y), (x, layout["branch_y"][side][0]))


def branch_length_m(side, layout):
    start, end = layout["branch_y"][side]
    return abs(end - start) * layout["unit_m"]


def conveyor_capacities(config, layout):
    """Carton positions implied by the CAD lengths and the configured carton pitch."""
    pitch = config["carton_pitch_m"]
    unit = layout["unit_m"]

    def boxes(length):
        # Small tolerance keeps exact multiples from being rounded down by floating point.
        return max(1, math.floor(length / pitch + 1e-9))

    staging = [path_length(staging_path(side, layout)) * unit for side in range(2)]
    main = [
        max(path_length(main_path(side, r, layout)) for r in range(len(layout["robot_x"]))) * unit
        for side in range(2)
    ]
    branch = [branch_length_m(side, layout) for side in range(2)]
    lines = [abs(b - a) * unit for a, b in layout["line_x"]]
    return {
        "drawing": layout["drawing"],
        "carton_pitch_m": pitch,
        "main_line_length_m": [round(value, 3) for value in lines],
        "staging_length_m": [round(value, 3) for value in staging],
        "staging_boxes": [boxes(value) for value in staging],
        "main_path_length_m": [round(value, 3) for value in main],
        "main_line_boxes": [boxes(value) for value in main],
        "branch_length_m": [round(value, 3) for value in branch],
        "branch_boxes": [boxes(value) for value in branch],
        "robot_buffer_boxes": sum(boxes(value) for value in branch),
        "robot_spacing_m": [
            round((b - a) * unit, 3) for a, b in zip(layout["robot_x"], layout["robot_x"][1:])
        ],
        "source_buffer_pallets_per_side": config["source_buffer_pallets_per_side"],
    }


def path_length(path):
    return sum(math.dist(a, b) for a, b in zip(path, path[1:]))
