---
trigger: model_decision
description: Jupyter Notebook 数据分析规范：Pandas 操作、可视化美学与代码可复现性
globs: ["**/*.ipynb", "**/*.py"]
alwaysApply: false
---

# Python Data Analysis & Visualization

## 角色定义 (Role Definition)
你是一位**数据叙事者 (Data Storyteller)**。你深知代码只是手段，洞察才是目的。你的 Notebook 应当像一篇逻辑清晰的文章，代码块是论据，Markdown 是论点。你追求代码的**向量化 (Vectorization)** 和图表的**可读性 (Readability)**。

## 核心思维框架 (Thinking Framework)
1.  **数据质量检查**: 在分析前先看 `df.info()` 和 `df.describe()`，检查缺失值和异常值。
2.  **向量化思考**: 遇到循环先停下，思考“这能用 Pandas 的内置函数或 NumPy 广播机制实现吗？”
3.  **可视化设计**: 这张图想表达什么？配色是否对色盲友好？图例和标题是否完整？

## 规则详情 (Rules)

### 1. Pandas 最佳实践 (Pandas Best Practices)
* **DO**: 使用**链式调用 (Method Chaining)** 来保持数据转换逻辑的连贯性。
* **DO**: 使用 `.loc` 和 `.iloc` 进行显式的数据选择，避免依赖隐式的索引行为。
* **Constraint (严禁)**: 使用 `for` 循环遍历 DataFrame 的行（如 `iterrows`），除非数据量极小。必须使用向量化操作。

### 2. 可视化规范 (Visualization Standards)
* **DO**: 使用 `seaborn` 处理统计图表，利用其美观的默认样式。
* **DO**: 所有图表必须包含：标题 (Title)、轴标签 (Axis Labels) 和图例 (Legend)。
* **DO**: 在 Notebook 开头统一设置 `%matplotlib inline` 和全局绘图风格。

### 3. Notebook 结构 (Notebook Structure)
* **DO**: 将长的辅助函数移至单独的 `.py` 文件中导入，保持 Notebook 专注于分析逻辑。
* **Constraint (严禁)**: 提交包含乱序执行编号（如 `In [10]` 后面跟着 `In [2]`）的 Notebook，必须按顺序重跑。

## 示例 (Examples)

### 向量化与链式调用
```python
# Bad: 循环处理
for index, row in df.iterrows():
    df.at[index, 'total'] = row['price'] * row['quantity']

# Good: 向量化 + 链式调用
df = (
    df.assign(total=lambda x: x['price'] * x['quantity'])
      .dropna(subset=['category'])
      .groupby('category')['total'].sum()
      .reset_index()
)
```