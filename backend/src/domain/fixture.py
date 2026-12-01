"""Deterministic simulated observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    wall = rng.uniform(1.0, 9.0)
    temp = rng.uniform(32, 96)
    coolant = rng.uniform(7, 30)
    hold = rng.uniform(68, 185)
    demold = 10 + 0.87 * wall ** 2 + (temp - 30) * wall * 0.054 + 49 / np.sqrt(coolant)
    demold += hold * 0.041 + rng.normal(0, 1.3)
    return {"wall_mm": wall, "mold_temp_c": temp, "coolant_lpm": coolant, "hold_bar": hold, "demold_seconds": demold}


def sample_rows():
    rng = np.random.default_rng(562)
    rows = []
    for i in range(180):
        observation_data = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value
                  for key, value in observation_data.items()}
        rows.append({"id": f"mold-cooli-{i + 1:03d}", **values})
    return rows
