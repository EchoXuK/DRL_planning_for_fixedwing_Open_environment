'''
Author: NEU-XuKuan
Date: 2026-01-12
Description: 统一配置加载器 - 确保所有模块使用相同的配置
'''
import os
import yaml
from dataclasses import dataclass
from typing import Optional

# ==============================================================================
# 配置数据类
# ==============================================================================

@dataclass
class ScalesConfig:
    """归一化尺度配置"""
    pos_scale: float
    vel_scale: float
    acc_scale: float
    time_scale: float
    
    def to_dict(self) -> dict:
        """转换为字典，方便传入 **kwargs"""
        return {
            'pos_scale': self.pos_scale,
            'vel_scale': self.vel_scale,
            'acc_scale': self.acc_scale,
            'time_scale': self.time_scale
        }

@dataclass
class ModelConfig:
    """模型架构配置"""
    num_points: int
    input_dim: int
    d_model: int
    nhead: int
    num_decoder_layers: int
    dim_feedforward: int
    dropout: float

@dataclass  
class TrainingConfig:
    """训练参数配置"""
    batch_size: int
    lr: float
    epochs: int
    weight_decay: float
    grad_clip: float

@dataclass
class PhysicsConfig:
    """物理约束配置"""
    v_max: float
    v_min: float
    a_max: float
    a_lat_max: float

@dataclass
class DataConfig:
    """数据路径配置"""
    data_file: str
    label_dir: str
    checkpoint_dir: str

@dataclass
class PhaseWeightsConfig:
    """单个阶段的权重配置"""
    w_expert_pos: float
    w_expert_time: float
    w_vel: float
    w_acc: float
    w_lat: float
    w_smooth: float
    w_time_reg: float = 0.0  # 默认值

@dataclass
class GatedLossConfig:
    """CurriculumGatedLoss 专用配置"""
    transition_k: float
    use_uncertainty_within_phase: bool

@dataclass
class CurriculumConfig:
    """课程学习配置"""
    strategy: str  # "update_curriculum" | "gated_loss" | "none"
    phase1_end: float
    phase2_end: float
    phase1: PhaseWeightsConfig
    phase2_target: PhaseWeightsConfig
    phase3: PhaseWeightsConfig
    gated: GatedLossConfig
    
    def __post_init__(self):
        """验证配置有效性"""
        valid_strategies = ["update_curriculum", "gated_loss", "none"]
        if self.strategy not in valid_strategies:
            raise ValueError(f"Invalid strategy '{self.strategy}'. Must be one of {valid_strategies}")
        
        if not (0.0 < self.phase1_end < self.phase2_end < 1.0):
            raise ValueError(f"Invalid phase boundaries: phase1_end={self.phase1_end}, phase2_end={self.phase2_end}")

@dataclass
class Config:
    """完整配置"""
    scales: ScalesConfig
    model: ModelConfig
    training: TrainingConfig
    physics: PhysicsConfig
    data: DataConfig
    curriculum: CurriculumConfig

# ==============================================================================
# 配置加载函数
# ==============================================================================

def _get_default_config_path() -> str:
    """获取默认配置文件路径（相对于当前脚本目录）"""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(script_dir, "config.yaml")

def load_config(config_path: Optional[str] = None) -> Config:
    """
    加载配置文件
    
    Args:
        config_path: 配置文件路径，默认为脚本同目录下的 config.yaml
        
    Returns:
        Config: 完整的配置对象
    """
    if config_path is None:
        config_path = _get_default_config_path()
    
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Config file not found: {config_path}")
    
    with open(config_path, 'r', encoding='utf-8') as f:
        raw_config = yaml.safe_load(f)
    
    # 解析各个配置块
    scales = ScalesConfig(**raw_config['scales'])
    model = ModelConfig(**raw_config['model'])
    training = TrainingConfig(**raw_config['training'])
    physics = PhysicsConfig(**raw_config['physics'])
    data = DataConfig(**raw_config['data'])
    # 解析课程学习配置（包含嵌套结构）
    curriculum_raw = raw_config['curriculum']
    
    # 解析各阶段权重配置
    phase1 = PhaseWeightsConfig(**curriculum_raw['phase1'])
    phase2_target = PhaseWeightsConfig(**curriculum_raw['phase2_target'])
    phase3 = PhaseWeightsConfig(**curriculum_raw['phase3'])
    gated = GatedLossConfig(**curriculum_raw['gated'])
    
    curriculum = CurriculumConfig(
        strategy=curriculum_raw['strategy'],
        phase1_end=curriculum_raw['phase1_end'],
        phase2_end=curriculum_raw['phase2_end'],
        phase1=phase1,
        phase2_target=phase2_target,
        phase3=phase3,
        gated=gated
    )
    
    config = Config(
        scales=scales,
        model=model,
        training=training,
        physics=physics,
        data=data,
        curriculum=curriculum
    )
    
    print(f"[Config] Loaded from {config_path}")
    print(f"[Config] Scales -> Pos:{scales.pos_scale:.0f}, Vel:{scales.vel_scale:.0f}, "
          f"Acc:{scales.acc_scale:.0f}, Time:{scales.time_scale:.0f}")
    
    return config

def load_scales_only(config_path: Optional[str] = None) -> ScalesConfig:
    """
    仅加载 scales 配置（用于轻量级场景）
    
    Args:
        config_path: 配置文件路径
        
    Returns:
        ScalesConfig: 尺度配置
    """
    if config_path is None:
        config_path = _get_default_config_path()
        
    with open(config_path, 'r', encoding='utf-8') as f:
        raw_config = yaml.safe_load(f)
    
    return ScalesConfig(**raw_config['scales'])

# ==============================================================================
# 测试代码
# ==============================================================================

if __name__ == "__main__":
    print("--- Testing Config Loader ---")
    
    config = load_config()
    
    print(f"\nScales: {config.scales}")
    print(f"Model: {config.model}")
    print(f"Training: {config.training}")
    print(f"Physics: {config.physics}")
    print(f"Data: {config.data}")
    
    print(f"\nScales as dict: {config.scales.to_dict()}")
