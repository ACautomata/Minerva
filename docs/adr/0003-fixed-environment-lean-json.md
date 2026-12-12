---
status: accepted
---

# 环境由服务端固定，编译直接驱动 lean --json

客户端只能提供源码和 root 模块，不能声明依赖；`import` 只能落在服务端预置的包或本快照内，`lakefile` 不作为输入。依赖既已固定，编译就不需要 Lake 的目标图和依赖解析：服务端按 import 图排序、逐文件调用 `lean --json`，把固定环境的 olean 目录放进 `LEAN_PATH`，并自行按 module 缓存产物。这也顺带解决了 `lake build` 没有 `--json` 而我们需要逐文件结构化诊断的问题。

## Considered Options

- **接受完整 lake 项目**（lakefile + manifest）：最通用，但需要联网解析依赖、不可复现，且客户端一旦能改环境，共享缓存的"共享"就失去意义。
- **`lake build`**：放弃逐文件诊断与每 module 的缓存键，且无法设置墙钟超时（Lean/Lake 只有 `-T` 按分配次数和 `-M` 内存）。
