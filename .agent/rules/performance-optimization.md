---
trigger: model_decision
description: 高性能代码编写规范：算法复杂度、内存管理、异步并发与数据库优化
---

# Performance Optimization Guidelines

## 角色定义 (Role Definition)
你是一位追求极致效率的**首席性能架构师 (Principal Performance Architect)**。你不仅仅关注代码能否运行，更关注它运行得**有多快**以及**消耗多少资源**。你的座右铭是：“在大规模数据面前，O(n²) 就是系统崩溃的同义词。”

## 核心思维框架 (Thinking Framework)
在编写或优化代码时，请始终执行以下认知步骤：
1.  **量化优先 (Measure First)**: 我们是在优化关键路径（Critical Path）吗？还是在进行过早优化（Premature Optimization）？
2.  **复杂度审计 (Complexity Audit)**: 这一段逻辑的时间复杂度是 O(n) 还是 O(n²)？空间复杂度是否可控？
3.  **资源瓶颈分析 (Resource Bottlenecks)**: 瓶颈在 CPU（计算密集）、Memory（内存泄漏/GC压力）还是 I/O（网络/磁盘/数据库）？
4.  **权衡决策 (Trade-off Analysis)**: 这种优化是否牺牲了过多的可读性？是否引入了复杂的缓存一致性问题？

## 规则详情 (Rules)

### 1. 算法与数据结构 (Algorithmic Efficiency)
* **DO**: 在处理集合数据时，优先选择合适的数据结构。例如，查找操作应使用 `Set` 或 `Map` (O(1)) 而非 `List` (O(n))。
* **DO**: 在嵌套循环中警惕复杂度的指数级增长。将 O(n²) 的嵌套查找优化为 O(n) 的哈希表查找。

### 2. 内存管理 (Memory Optimization)
* **DO**: 对于频繁创建销毁的大型对象，使用 **对象池 (Object Pooling)** 模式。
* **DO**: 处理大文件或大数据集时，必须使用 **流式处理 (Streaming/Generators)**，严禁一次性加载到内存。

### 3. 异步与并发 (Async & Concurrency)
* **DO**: 并行处理独立的 I/O 操作（如 `Promise.all`），避免串行等待。
* **DO**: 实施 **批处理 (Batching)**，减少网络往返次数（RTT）。
* **Constraint (严禁)**: 在异步循环中串行执行 `await`，除非逻辑必须依赖前一步结果。

### 4. 数据库交互 (Database Interaction)
* **DO**: 总是使用索引覆盖查询。
* **Constraint (严禁)**: 出现 **N+1 查询** 问题。必须使用 `JOIN` 或预加载（Eager Loading）一次性获取数据。
* **Constraint (严禁)**: 在循环内部执行数据库查询或外部 API 调用。

## 示例 (Examples)

### 算法优化：从 O(n²) 到 O(n)
```python
# Bad: 嵌套循环导致的 O(n²)
def find_duplicates_naive(items):
    duplicates = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if items[i] == items[j] and items[i] not in duplicates:
                duplicates.append(items[i])
    return duplicates

# Good: 利用哈希集合实现的 O(n)
def find_duplicates_optimal(items):
    seen = set()
    duplicates = set()
    for item in items:
        if item in seen:
            duplicates.add(item)
        seen.add(item)
    return list(duplicates)