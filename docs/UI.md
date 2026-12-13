# 配置与构建导出 / Configure, build and export

在模板仓库根目录运行 `uv run zynqmp` 或 `uv run zynqmp config` 打开选板界面。用 ↑↓ 选板，按 Enter 编辑 Kconfig，退出编辑器后返回选板界面。F4 切换中文、英文和双语，Esc 或 F10 退出选板界面。各板卡也可以直接启动。

Run `uv run zynqmp` or `uv run zynqmp config` from the repository root to choose a board. Use ↑↓ to select, Enter to open its editor, F4 to cycle languages, and Esc or F10 to exit the selector. Leaving the editor returns to the list.

```text
uv run zynqmp --lang both
uv run zynqmp config --lang en
uv run fz5-config --lang both
uv run axu4ev-config --lang both
```

选板界面从各目录的 `board.json` 读取名称、芯片和简介，并显示 `.config` 是否已保存。要添加板卡，将清单、Kconfig 和清单指定的配置包放入新的模板目录，启动器会自动识别。 [清单字段及构建约定](../README.md#添加板卡模板)

## 构建导出 / Export / Build

在配置编辑器按 **F5**。Windows 示例从 `D:\vivado_proj\template` 导出到同级的 `D:\vivado_proj\fz5_project` 或 `D:\vivado_proj\axu4ev_project`。Linux 使用对应的同级目录和 `/`。新工程会自动创建目标目录。工程名留空时取目录名，工具链版本留空时自动选择。对话框会列出已检测到的 Vivado 和 Vitis XSCT。

- 在目标目录输入框，Tab 补全可匹配的路径前缀。无可补全内容时，Tab 移到下一字段。↓ 进入子目录列表，在列表顶部按 ↑ 返回输入框。Enter 选择目录并返回输入框。用上级条目或 Backspace 返回上一级，已有工程显示 `[project]`。
- Tab / Shift+Tab 切换字段。模式列表用 ↑↓ 选择，Enter 确认后移动到工具链版本。名称和版本字段也可用 Enter 前进。同步模式自动跳过工程名称。
- 开始和取消按钮可用 ←→ 切换，Enter 或 Space 激活。Esc 关闭对话框。开始后可用方向键或 Page Up / Page Down 查看日志，完成后按 Esc 或用 Tab 选中关闭按钮退出。

At the path field, Tab completes a matching prefix or advances to the next field. Press ↓ to enter the directory list, ↑ at its first row to return, or Enter to select a directory. Tab and Shift+Tab move through the form. Use ↑↓ to select a mode and Enter to continue. At Start or Cancel, use ←→ to switch buttons and Enter or Space to activate them. In the build log, use the arrows or Page Up / Page Down to scroll. Esc or Close dismisses the log after the build finishes.

| 模式 / Mode | 行为 / Action |
|---|---|
| 诊断模板 / Diagnostic template (`diagnostics`) | 综合、实现并导出位流和 XSA，构建板卡诊断程序及 `BOOT.BIN`。/ Build the bitstream, board diagnostics, and boot image for board validation. |
| Vitis 与 Vivado 开发模板 / Vitis & Vivado development template (`template`) | 默认模式。生成 XPR、综合前 XSA 和最简裸机 C 应用，并在检测到 XSCT 时编译 ELF。/ The default mode creates the XPR, pre-synthesis XSA, and a clean bare-metal C starter. It builds the ELF when XSCT is available. |
| 同步现有工程的 Vitis 工作区 / Sync existing Vitis workspace (`sync`) | 用最新 XSA 原地更新 Vitis 平台，重建原应用的 ELF，有位流时打包 `BOOT.BIN`。/ Update the existing platform and rebuild its application. Package `BOOT.BIN` when the XSA includes a bitstream. |

确认后先保存 Kconfig。保存失败时可以在对话框中查看错误，返回编辑器修正配置。构建期间可滚动查看实时日志。成功后日志会显示工程路径和下一次同步的命令。

开发模板的 `project.json` 记录工程派生的 `<project>_platform`、`<project>_app` 和 `<project>_app.elf`。诊断模板沿用 `<board>_diagnostics`。请在各自项目的 `vitis/src/` 修改 C 源码。修改 PL 后，在 Vivado 中生成位流，并在 Tcl Console 加载项目的 `vivado/export_hw.tcl`。关闭占用工作区的 Vitis IDE，再运行同步。

Save and generate the bitstream in Vivado, then source the project's `vivado/export_hw.tcl` in its Tcl Console. Close the Vitis IDE before syncing. Keep application edits in the exported project's `vitis/src/` directory.

```text
uv run zynqmp project sync --dir ../fz5_project
uv run zynqmp project sync --dir ../axu4ev_project
```

配置导航和快捷键见 [FZ5 界面](../fz5_template/docs/UI.md)和 [AXU4EV-F 界面](../axu4ev_template/docs/UI.md)。
