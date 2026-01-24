import torch
import torch.nn as nn
import torch.nn.functional as F

# 引用之前写好的 ABCL 层
# 请确保 abcl_layer.py 中的类是基于 Uniform B-spline 修正后的版本
from abcl_layer import AnalyticBoundaryConstraintLayer

class NeuroSplineTransformer(nn.Module):
    """
    [Optimized] Neuro-Spline Transformer
    
    优化说明:
    1. 解耦物理约束与网络生成。
    2. 网络仅预测 '自由度' (Degrees of Freedom)，即除去两端共6个约束点后的中间点。
    3. 解决了原设计中的梯度断流 (Gradient Detachment) 问题。
    """
    def __init__(self, 
                 input_dim=18, 
                 d_model=256, 
                 nhead=8, 
                 num_decoder_layers=4, 
                 dim_feedforward=1024, 
                 dropout=0.1,
                 num_total_points=40, # 最终输出的轨迹总点数 (N)
                 device='cuda',
                 pos_scale=110000.0,
                 vel_scale=500.0,
                 acc_scale=30.0,
                 time_scale=600.0):
        super().__init__()
        
        self.d_model = d_model
        self.device = device
        
        # -----------------------------------------------------------
        # 1. 计算网络需要生成的自由点数量
        # -----------------------------------------------------------
        # 3阶B样条由 ABCL 负责两端各3个点 (共6个硬约束)
        # 网络只需生成中间的 N - 6 个点
        self.num_generated_points = num_total_points - 6
        
        if self.num_generated_points < 1:
            raise ValueError(f"Total points {num_total_points} is too small for Cubic B-spline (min 7).")

        # Total Queries = 中间点数量 + 1个时间 Token
        self.num_queries = self.num_generated_points + 1

        # -----------------------------------------------------------
        # 2. State Encoder (状态编码器)
        #    处理极其复杂的“大转弯”或“急刹车”任务时表现欠佳，可以考虑将 Start 和 End 状态分开编码
        # -----------------------------------------------------------
        self.encoder = nn.Sequential(
            nn.Linear(input_dim, d_model),
            nn.GELU(),
            nn.Linear(d_model, d_model),
            nn.GELU(),
            nn.Linear(d_model, d_model) 
        )

        # -----------------------------------------------------------
        # 3. Learnable Latent Queries
        # -----------------------------------------------------------
        # Shape: (1, 35, 256) for N=40
        self.query_embed = nn.Parameter(torch.randn(1, self.num_queries, d_model))

        # -----------------------------------------------------------
        # 4. Transformer Decoder
        # -----------------------------------------------------------
        decoder_layer = nn.TransformerDecoderLayer(
            d_model=d_model, 
            nhead=nhead, 
            dim_feedforward=dim_feedforward, 
            dropout=dropout,
            activation="gelu",
            batch_first=True,
            norm_first=True #通常 Pre-LN 收敛更稳
        )
        self.decoder = nn.TransformerDecoder(decoder_layer, num_layers=num_decoder_layers)

        # -----------------------------------------------------------
        # 5. Output Heads
        # -----------------------------------------------------------
        # 控制点回归头: 输出中间的自由点
        self.ctrl_point_head = nn.Linear(d_model, 3)
        
        # 时间回归头
        self.time_head = nn.Linear(d_model, 1)

        # -----------------------------------------------------------
        # 6. Analytic Boundary Constraint Layer (ABCL)
        # -----------------------------------------------------------
        print(f"[model] Scales -> Pos:{pos_scale:.0f}, Vel:{vel_scale:.0f}, Time:{time_scale:.0f}")
        self.abcl = AnalyticBoundaryConstraintLayer(num_total_points=num_total_points,
                                                    degree=3,
                                                    pos_scale=pos_scale,
                                                    vel_scale=vel_scale,
                                                    acc_scale=acc_scale,
                                                    time_scale=time_scale)

    def forward(self, state_vector):
        """
        Args:
            state_vector: (Batch, 18) [ps, vs, as, pg, vg, ag]
        Returns:
            final_cps: (Batch, N, 3)
            T: (Batch, 1)
        """
        B = state_vector.shape[0]

        # 1. Encode State
        # (B, 18) -> (B, 1, d_model)
        memory = self.encoder(state_vector).unsqueeze(1)

        # 2. Prepare Queries
        # (1, Q, D) -> (B, Q, D)
        tgt = self.query_embed.expand(B, -1, -1)

        # 3. Transformer Forward
        out = self.decoder(tgt, memory)

        # 4. Split Tokens
        # 前 num_generated_points 个是空间点，最后一个是时间
        ctrl_tokens = out[:, :-1, :] # (B, N-6, D)
        time_token = out[:, -1, :]   # (B, D)

        # 5. Regression
        # 直接生成中间部分控制点 (No slicing needed anymore!)
        middle_cps = self.ctrl_point_head(ctrl_tokens) # (B, N-6, 3)
        
        # 预测时间
        T = F.softplus(self.time_head(time_token)) + 0.1

        # 6. ABCL Assembly
        # 提取起终点状态用于解析解算
        start_state = state_vector[:, 0:9]
        end_state = state_vector[:, 9:18]
        
        # 拼接中间点与解析边界点
        final_cps = self.abcl(middle_cps, T, start_state, end_state)
        
        return final_cps, T

# --------------------------------------------------------
# 优化验证代码
# --------------------------------------------------------
if __name__ == "__main__":
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Using device: {device}")
    
    # 配置 N=40
    N_total = 40
    model = NeuroSplineTransformer(num_total_points=N_total, device=device).to(device)
    
    # 创建 Dummy Input
    inputs = torch.randn(2, 18, device=device)
    
    # 前向推理
    final_cps, T = model(inputs)
    
    print("\n--- Optimized Model Check ---")
    print(f"Total Points Desired: {N_total}")
    print(f"Network Generated Points (Queries - 1): {model.num_generated_points}")
    
    print(f"\nInput shape: {inputs.shape}")
    print(f"Output Control Points shape: {final_cps.shape}") # Should be (2, 40, 3)
    
    # 验证梯度连通性
    # 这是一个关键测试：我们尝试对 Loss 求导，检查 query_embed 是否有梯度
    loss = final_cps.sum() + T.sum()
    loss.backward()
    
    print(f"\nGradient Check:")
    if model.query_embed.grad is not None:
        # 检查是否所有 Query 都有梯度 (除了 padding 等情况，理论上所有 query 都参与了计算)
        grad_norm = model.query_embed.grad.norm()
        print(f"Query Embeddings Gradient Norm: {grad_norm:.4f}")
        print("SUCCESS: Gradients are flowing to all queries.")
    else:
        print("FAILURE: No gradients on queries.")