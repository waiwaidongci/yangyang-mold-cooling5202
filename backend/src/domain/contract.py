"""Input contract for 模具脱模等待时长预估."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-mold-cooling'
TITLE = '模具脱模等待时长预估'
METHOD = '极端随机树回归'
TEAM = '望原餐具代工坊注塑组'
WORKFLOW = '换模后按件壁厚、模温、冷却通道流量和保压量排脱模等待，厚壁与高模温叠加容易压过经验公式。'
DOWNSTREAM = '向排产岗提供脱模等待估计、误差切片和可能超过预留的厚壁件。'
RECONCILIATION = (
    '机台与质检各自记件号，对号确认同一件后按模次整组进训练或留出；'
    '晚到对号合并复测单按原号留执、单件只评一次，秒数分歧等质检定值；'
    '留出件被连到已用于拟合的模次时，整个模次退出留出。'
)
RESOURCE = 'demold-cycles'
SAMPLE_FILE = 'demold-m12-cycle.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'predicted_demold_seconds'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    wall_mm: float = Field(ge=0.4, le=12)
    mold_temp_c: float = Field(ge=12, le=150)
    coolant_lpm: float = Field(ge=1, le=60)
    hold_bar: float = Field(ge=5, le=240)
    demold_seconds: float = Field(ge=1, le=240)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    trees: int = Field(64, ge=16, le=128)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
