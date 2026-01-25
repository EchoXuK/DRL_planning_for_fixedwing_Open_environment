🚀 GitHub + VSCode 双电脑同步操作手册
✅ 已完成的操作（第一台电脑）
bash
复制
# 代码已成功初始化并推送到 GitHub
git init
git add .
git commit -m "Initial commit"
git remote add origin https://github.com/EchoXuK/DRL_planning_for_fixedwing_Open_environment.git
git branch -M main
git push -u origin main

# 上传状态：109个文件 | 1.11MB | 远程分支 'main' 已创建
🎯 第二台电脑配置步骤
1️⃣ 安装必要工具
下载并安装 Git
下载并安装 VSCode
2️⃣ 克隆仓库到本地
bash
复制
# 进入目标目录（示例为 D 盘）
cd D:\我的项目

# 克隆远程仓库
git clone https://github.com/EchoXuK/DRL_planning_for_fixedwing_Open_environment.git

# 进入项目目录
cd DRL_planning_for_fixedwing_Open_environment

# 使用 VSCode 打开项目
code .
🔄 日常同步工作流程
表格
复制
操作场景	推荐方式	具体命令/操作
开始工作前	终端命令	git pull
完成工作后	VSCode 图形界面	源代码管理 → 输入提交信息 → 点击 ✓ 提交 → 点击同步图标
完成工作后	终端命令	git add . → git commit -m "描述" → git push
快捷同步	VSCode 左下角	点击同步图标（循环箭头）
⚠️ 关键配置
创建 .gitignore 文件（必须操作）
在项目根目录创建 .gitignore 文件，内容如下：
gitignore
复制
# Python 缓存
__pycache__/
*.pyc
*.pyo
*.pyd
.env
venv/

# 大型数据文件（避免占用仓库空间）
data/
*.csv
*.h5
*.pkl

# 模型文件
models/
*.h5
*.pth
*.pt

# 日志文件
logs/
*.log

# IDE 配置
.vscode/
.idea/
创建后提交到仓库：
bash
复制
git add .gitignore
git commit -m "添加 .gitignore 配置"
git push
🔧 常见问题处理
❌ 问题：fatal: unable to access... 代理错误
原因：Git 配置了本地代理（端口 7890）但未运行
解决方案：
bash
复制
git config --global --unset http.proxy
git config --global --unset https.proxy
❌ 问题：LF will be replaced by CRLF 警告
原因：Windows 与 Linux 换行符差异
处理：忽略即可，不影响正常使用
❌ 问题：推送失败或冲突
解决方案：
bash
复制
# 先拉取远程更新，再推送
git pull
git push
📝 同步功能验证测试
在电脑 A（第一台）执行：
bash
复制
echo "同步测试 - 电脑A" >> README.md
git add README.md
git commit -m "测试双电脑同步功能"
git push
在电脑 B（第二台）执行：
bash
复制
git pull
# 应能看到 README.md 中新增的"同步测试 - 电脑A"内容
📌 核心原则
表格
复制
黄金法则	说明
先拉后推	每次开始工作前务必 git pull 获取最新代码
小而频繁	完成一个小功能就提交一次，避免大量代码积压
及时同步	每天至少推送 1-2 次，确保另一台电脑代码最新
清晰描述	提交信息写明做了什么，方便后续追踪
🎉 仓库信息
远程仓库地址：https://github.com/EchoXuK/DRL_planning_for_fixedwing_Open_environment.git
主分支：main
当前状态：✅ 已配置完成，可正常使用