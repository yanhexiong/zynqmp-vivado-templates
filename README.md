# ZynqMP 可配置 Vivado / Vitis 工程模板

[![CI](https://github.com/yanhexiong/zynqmp-vivado-templates/actions/workflows/ci.yml/badge.svg)](https://github.com/yanhexiong/zynqmp-vivado-templates/actions/workflows/ci.yml)
[![Release](https://github.com/yanhexiong/zynqmp-vivado-templates/actions/workflows/release.yml/badge.svg)](https://github.com/yanhexiong/zynqmp-vivado-templates/actions/workflows/release.yml)

面向 **Windows** 和 **Linux** 的 Zynq UltraScale+ MPSoC 一体化工程模板。提供类似 Linux `menuconfig` 的全屏终端配置界面（纯键盘可用，支持中/英/双语），统一串联 **Kconfig 硬件配置 → Vivado 建工程/出位流 → Vitis Classic 工作区联动同步 → `BOOT.BIN` 打包 → JTAG/串口上板验证**。

## 支持的开发板

根目录启动时会自动扫描 `*/board.json` 发现可用板卡模板，无需硬编码。当前内置以下两款已完成真机验证的开发板：

| 开发板 | 板卡 ID | 默认器件 | 共享 DDR4 | 硬件模板 | 裸机诊断 | 真机验证 |
|---|---|---|---|---|---|---|
| EdgeBoard FZ5C / FZ5D | `fz5` | `xczu5ev-sfvc784-1-i` | 4 GiB / 8 GiB（默认 FZ5D） | [fz5_template](fz5_template/README.md) | [fz5_vitis](fz5_vitis/README.md) | [FZ5 验证记录](fz5_template/docs/VALIDATION.md) |
| ALINX AXU4EV-F | `axu4ev` | `xczu4ev-sfvc784-2-i` | 4 GiB | [axu4ev_template](axu4ev_template/README.md) | [axu4ev_vitis](axu4ev_vitis/README.md) | [AXU4EV-F 验证记录](axu4ev_template/docs/VALIDATION.md) |

---

## 一、环境准备

1. **Python 包管理工具**：安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)（仓库锁文件统一管理 Python 3.10+、Textual 和 pyserial，无需手动 `pip install`）：
   - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
   - Linux / macOS: `curl -LsSf https://astral.sh/uv/install.sh | sh`
2. **Xilinx / AMD 工具链**（基线验证版本为 **2023.1**）：
   - 生成硬件工程与位流：**Vivado 2023.1**
   - 构建裸机软件与打包启动镜像：**Vitis Classic 2023.1**（需包含 `xsct` 与 `bootgen`）
   - 若通过**无图形界面的 Linux SSH** 构建 Vitis Classic 工作区，请确保 `Xvfb` 在 `PATH` 中（XSCT 会自动拉起虚拟显示）

---

## 二、快速开始（推荐流程）

### 1. 获取仓库并同步 Python 环境

从 GitHub 克隆仓库（或从 [Releases](https://github.com/yanhexiong/zynqmp-vivado-templates/releases) 下载对应版本的压缩包解压）：

```bash
git clone https://github.com/yanhexiong/zynqmp-vivado-templates.git
cd zynqmp-vivado-templates

# 创建虚拟环境并安装全部依赖（只需首次执行）
uv sync

# 检查本机自动识别到的 Vivado / Vitis 工具链
uv run zynqmp toolchains
```

### 2. 直接进入全屏配置菜单

在仓库根目录直接运行：

```bash
uv run zynqmp
# 或显式指定语言：zh / en / both
uv run zynqmp --lang zh
uv run zynqmp config --lang both
```

- **选板界面**：自动列出已发现的板卡、芯片与配置状态。`↑`/`↓` 选板，`Enter` 进入配置编辑器，`F4` 切换语言，`Esc`/`F10` 退出。退出某板卡编辑器后会自动回到选板列表。
- **配置编辑器**：`↑`/`↓` 浏览，`Enter` 进入子菜单或修改数值，`空格` 开关选项，`F2` 保存配置，`F3` 加载预设，`F4` 切换语言，`Ctrl+Z` 撤销，**`F5` 打开「构建导出」弹窗**。
- 也可直接跳过选板打开单板配置器：`uv run zynqmp config fz5`、`uv run fz5-config`、`uv run axu4ev-config`（仍兼容 `uv run --project fz5_template fz5-config`）。
- 完整纯键盘操作说明与快捷键见 [界面和键位说明](docs/UI.md)。

### 3. 按 `F5` 构建导出（或使用 CLI）

按 `F5` 后选择导出目录、工程名（可选）、导出模式和工具链版本（留空自动选择），弹窗内全程支持纯键盘操作（`Tab`/`Shift+Tab` 切焦点，`↓`/`Enter` 选目录，`↑`/`↓` 选模式，`←`/`→` 切按钮，`Esc` 关闭）并实时滚动输出 Vivado/Vitis 日志。

> 建议把用户工程导出到模板仓库的**同级目录**（如 `../fz5_project`），与模板仓库彻底隔离，避免后续更新模板覆盖你的工程。

---

## 三、三种导出模式详解

TUI `F5` 弹窗与命令行均提供以下 **3 种模式**（按弹窗顺序）：

| 模式 | CLI 子命令 | 适用场景 | 执行内容与默认组件命名 |
|---|---|---|---|
| **1. 诊断模板** | `diagnostics` | 拿到板子后先跑一轮全套外设/DDR/PL 测试，验证模板与硬件是否适配 | 运行 Vivado 综合、布局布线并导出含位流的 XSA，编译板级诊断程序并打包 `BOOT.BIN`。沿用 `<board>_platform`、`<board>_diagnostics`、`<board>_diagnostics.elf`。 |
| **2. Vitis 与 Vivado 开发模板** | `template` | 日常新应用开发（默认推荐） | 创建自包含 Vivado 工程、BD、约束与综合前 XSA；检测到 XSCT 时立即建立干净的 Vitis 工作区与最简起步 `main.c`（打印工程/板卡/DDR/时钟信息）。组件名按工程名派生（如 `fz5_demo` 生成 `fz5_demo_platform`、`fz5_demo_app`、`fz5_demo_app.elf`，不再叫 `*_diagnostics`）。 |
| **3. 同步现有工程的 Vitis 工作区** | `sync` | 修改 PL 或 C 代码后原地刷新软件与启动镜像 | 复用 `project.json` 中的组件名与 `vitis/src/`，自动查找最新 XSA，提取内嵌位流、原地更新 Vitis 平台、重编 FSBL/PMUFW/应用 ELF，并在存在位流时打包 `BOOT.BIN`。 |

### 命令行等价操作

```bash
# （可选）非交互修改 Kconfig 配置
uv run fz5-config set PL_RESERVED_MB=2048 PS_USB0=n

# 1) 诊断模板：完整构建 + 板级诊断 ELF + BOOT.BIN
uv run zynqmp project diagnostics fz5 --dir ../fz5_board_test
uv run zynqmp project diagnostics axu4ev --dir ../axu4ev_board_test

# 2) 开发模板：初始化 Vivado + 干净 Vitis 工程（可加 --skip-vitis 仅建硬件）
uv run zynqmp project template fz5 --dir ../fz5_project --name fz5_demo
uv run zynqmp project template axu4ev --dir ../axu4ev_project --name axu4ev_demo

# 3) 同步现有工程（加 --no-boot 可跳过 BOOT.BIN 打包；加 --xsa <路径> 可手动指定 XSA）
uv run zynqmp project sync --dir ../fz5_project
```

> 兼容说明：`init` 仍保留为 `template` 别名；`build` / `full` 对新工程执行 `diagnostics`，对已有工程从其 `.xpr` 执行完整构建并保留原有工程类型、组件名和 `vitis/src/`。

### 导出工程目录结构

每个导出的工程完全自包含，后续改动模板仓库不会影响已导出的项目：

```text
<target>/
├── project.json       工程类型、平台/应用/ELF 名称、配置 ID、相对路径、工具链版本与 SHA-256 哈希
├── config/            .config 及生成的 Tcl、JSON、C 头文件、Linux 设备树片段 (*-memory.dtsi)
├── vivado/            <project_name>.xpr、工程源文件与项目专属 export_hw.tcl
├── hw/                配置交接文件、综合前 XSA、最新 XSA 与提取出的配套 BIT
└── vitis/
    ├── src/           你的可编辑源码目录（main.c、lscript.ld、配置头文件；诊断模板另含 test_options.h）
    ├── workspace/     Vitis Classic 平台与应用工作区
    └── build-record.json、<app_name>.elf、BOOT.BIN（含位流时生成）
```

---

## 四、日常迭代工作流（修改 PL 与修改 C 代码）

### 1. 修改 PL 逻辑后如何同步到 Vitis

1. 在 Vivado 中打开 `<target>/vivado/<project_name>.xpr`，修改 Block Design / RTL / 约束后执行 **Generate Bitstream**。
2. 在 Vivado 下方的 **Tcl Console** 中加载该项目自带的导出脚本（Windows 路径同样使用正斜杠 `/`）：
   ```tcl
   source {D:/vivado_proj/fz5_project/vivado/export_hw.tcl}
   ```
   （Linux 示例：`source {/home/user/fz5_project/vivado/export_hw.tcl}`）
3. 关闭占用该工作区的 Vitis IDE，在模板仓库根目录执行同步（或在 TUI 按 `F5` 选择「同步现有工程」）：
   ```bash
   uv run zynqmp project sync --dir ../fz5_project
   ```
   同步会自动校验 XSA 完整性、提取配套 `.bit`、原地 `platform config -updatehw`、重建 FSBL/PMUFW/ELF 并生成最新 `BOOT.BIN`。

### 2. 修改裸机 C 代码

直接编辑 `<target>/vitis/src/` 下的文件（如 `main.c`、`lscript.ld`），然后运行 `uv run zynqmp project sync --dir ../fz5_project`，工具会将源码同步进工作区重新编译，不会丢失你的改动。

> 如需多个项目采用不同 Kconfig，可在创建项目时传 `--config <路径>`。

---

## 五、上板下载（JTAG 与串口）

接好 JTAG 线缆与调试串口后即可直接下载运行（Windows 串口为 `COMx`，Linux 为 `/dev/ttyUSB0` 等）；可通过 `--server` 和 `--cable` 指定 `hw_server` 与线缆。串口诊断日志默认保存在 `<target>/vitis/`：

```bash
# 通过 JTAG 下载 PMUFW、FSBL、位流与 ELF
uv run zynqmp project jtag --dir ../fz5_board_test

# 捕获串口输出（可加 --jtag 自动触发下载）
uv run zynqmp project serial --dir ../fz5_board_test --console COM7
uv run zynqmp project serial --dir ../axu4ev_board_test --console /dev/ttyUSB0 --jtag
```

---

## 六、工具链选择与模板内构建

- `uv run zynqmp toolchains` 自动扫描标准安装目录（Windows 各盘符 `Xilinx`/`AMD`、Linux `/tools` `/opt` `~/Xilinx` 等）、`PATH` 以及 `XILINX_VIVADO` / `XILINX_VITIS` 环境变量。
- 可通过 `--tool-version 2023.1` 选择版本，或使用 `--vivado-dir` / `--vitis-dir` 显式指定安装根目录；加 `--strict-version` 强制要求 Vivado 2023.1。
- 原有模板内构建子命令继续可用（两块板的 `export/` 均内置了默认板型的预验证硬件包，[Releases](https://github.com/yanhexiong/zynqmp-vivado-templates/releases) 中也同步提供独立压缩包）：

```bash
uv run zynqmp vivado fz5 project
uv run zynqmp vitis fz5 build
uv run zynqmp vitis fz5 boot
uv run zynqmp matrix axu4ev
```

---

## 七、扩展自定义板卡模板（零硬编码）

在仓库根目录下新建 `<board>_template/` 目录，放入 `board.json`、`Kconfig`、`configs/` 和清单指定的 Python 配置包，以及对应的 Vitis 源码目录即可：

- `board.json` 声明板卡 `id`、中英文名称/简介、默认器件、配置包与 CLI 名称、默认/矩阵预设、Vitis 目录、硬件/诊断文件名与串口匹配规则。参考 [fz5_template/board.json](fz5_template/board.json) 与 [axu4ev_template/board.json](axu4ev_template/board.json)。
- 配置包通过 `__main__.py` 提供 CLI，并通过 `cli.load_model(template_root)` 提供构建配置模型。
- 根命令每次启动自动扫描 `*/board.json`，新板卡无需修改 `scripts/` 即可自动出现在 `uv run zynqmp` 选板界面与全部 CLI 子命令中。若希望额外暴露独立 `uv run <board>-config` 命令，将其加入根 `pyproject.toml` 的 `[tool.uv.workspace]` 即可。

---

## 八、自动化测试与 GitHub Actions 发布

### 本地运行全部 5 套单元测试

```bash
uv run python -m unittest discover -s tests -v
uv run python -m unittest discover -s fz5_template/tests -v
uv run python -m unittest discover -s axu4ev_template/tests -v
uv run python -m unittest discover -s fz5_vitis/tests -v
uv run python -m unittest discover -s axu4ev_vitis/tests -v
```

### GitHub Actions CI & Release

- **CI（[.github/workflows/ci.yml](.github/workflows/ci.yml)）**：每次推送到 `main` 或发起 PR 时，自动在 **Ubuntu Linux** 和 **Windows** 双平台执行 `uv sync --frozen`、CLI 入口检查、内置硬件包校验与全部 5 套单元测试。
- **Release（[.github/workflows/release.yml](.github/workflows/release.yml)）**：推送 `v*` 标签（如 `v0.3.0`）或手动触发 workflow 后，先通过 Linux + Windows 全量测试，再自动构建并发布 GitHub Release 产物：
  - `zynqmp-vivado-templates-<tag>.tar.gz` / `.zip`（完整模板源码包）
  - `fz5-default-hw-bundle-<tag>.zip` / `axu4ev-default-hw-bundle-<tag>.zip`（已校验的默认板型硬件交接包 + BD 快照）
  - Python wheels（`zynqmp_workflow`、`fz5_config`、`axu4ev_config`）
  - `SHA256SUMS.txt`（全部制品的 SHA-256 校验清单）

---

## 硬件内存说明

两款开发板的 PL 与 PS 均共享 PS 侧 DDR4。通过 Kconfig 中的 `PL_RESERVED_MB` 从高地址 DDR4 尾部为 PL/DMA 预留内存区间，保存配置后会自动生成可供 Linux 设备树合入的 `*-memory.dtsi` 片段与 Vitis 头文件约定。真机测试细节见 [FZ5 验证记录](fz5_template/docs/VALIDATION.md) 与 [AXU4EV-F 验证记录](axu4ev_template/docs/VALIDATION.md)。
