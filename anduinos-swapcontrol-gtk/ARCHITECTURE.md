# anduinos-swapcontrol-gtk — 架构笔记

## 职责

AnduinOS 虚拟内存配置的 GTK4 GUI。它必须区分三种完全不同的对象：

- 安装器创建的磁盘 Swap 分区：只读展示，不在线调整大小；
- 旧版 AnduinOS 的 `/swapfile`：继续支持启停和调整大小；
- Zram/Zswap/sysctl：写声明式配置，并交给 `anduinos-swap-config` 应用。

它始终提供独立的 **Memory Protection（内存保留）** 侧边栏标签页：当可选的 `anduinos-uresourced` 后端已安装时，用于配置桌面 cgroup 内存回收保护与前台应用优先级；当后端未安装时，展示缺失卡片并提供通过单一 Polkit helper（`install-memory-protection`）弹窗流式安装（含进度条与可展开的 Advanced Output 终端输出），安装完成后自动切换回完整配置界面。

`/proc/swaps` 中发现一个非 Zram 设备，绝不意味着它就是 `/swapfile`。状态读取和
写入目标必须使用同一个明确的设备身份。

## Swap 分区

新版安装器为 Btrfs 和 ext4 都创建动态大小的专用 Swap 分区。GUI 显示设备路径、
容量和使用量，但不提供大小滑块。在线扩大该分区可能需要移动紧邻的根分区，不能
包装成普通设置操作。

分区容量由安装器策略决定：至少 2 GiB，保留至少 20 GiB 根空间，空间允许时优先
满足向上取整的 RAM + 1 GiB，否则使用 RAM/2 的回退目标并封顶 64 GiB。

## `/swapfile` 兼容层

老用户已有的 `/swapfile` 是稳定、受支持的兼容路径。GUI 单独显示它；不存在时大小
为 0 GiB，绝不能把 Swap 分区的容量填入这个滑块。

- 支持 ext2/ext3/ext4/XFS；
- 新大小最多 64 GiB，并始终为系统保留 20 GiB 可用空间；
- Apply 仅在大小确实变化时触发文件替换；
- `swapoff` 失败时不得修改文件；
- 空间足够时先构建并验证替换文件，再切换路径；
- 空间不足以同时容纳新旧文件时，释放已停用的旧文件，并在失败时重建旧容量；
- 开关同步维护 `/etc/fstab`，而不是只改变当前启动周期；
- 0 GiB 表示停用、移除 `/swapfile` 及其 fstab 项。

AnduinOS 默认 Btrfs 根禁止创建额外 `/swapfile`。即使正确创建 NOCOW Swapfile，活跃
文件仍会阻止包含它的 `@root` 子卷被 Disk Snapshots Manager 创建恢复点。增加第七个 `@swap` 子卷属于
安装器和 Disk Snapshots Manager 的系统 ABI 变更，不能由这个 App 私自创建。

## 休眠健康状态

“内核提供 suspend-to-disk”不等于“休眠已经配置”。**Overview** 与 **Disk Swap** 只有在以下条件全部
满足时才显示 Ready：

1. `/sys/power/state` 支持 `disk`，并且存在可用的 `/sys/power/disk` 模式；
2. 内核命令行或 initramfs 配置声明了 resume 目标；
3. UUID/路径能够解析为真实设备；
4. 该目标当前是活跃 Swap；
5. 目标容量至少达到向上取整的 RAM + 1 GiB。

容量判断使用 Swap 文件的真实长度或块设备的真实容量，而不是 `/proc/swaps` 扣除
Swap header 后的可用页数，避免将安装器精确创建的容量误报为不足。

对于 Swapfile，resume 依赖底层块设备和 `resume_offset`。已作为 resume 目标的
`/swapfile` 禁止调整大小，因为重新分配会改变物理 offset；用户必须先禁用休眠。
关闭该文件也必须显示明确警告；即使文件暂时 inactive，仍保持目标身份和调整锁。
无关的 Swap 分区休眠配置不会阻止调整兼容文件。

## 桌面内存保留（Memory Protection）

`anduinos-swapcontrol-gtk` 同时构建 `noble-addon`、`resolute-addon` 与 `stonking-addon`，而 `anduinos-uresourced` 仅提供于 `resolute-addon` 与 `stonking-addon` 且允许用户自行卸载。因此：

- 窗口启动时检测 `/usr/lib/anduinos-uresourced/helper` 是否存在；
- 不存在时直接隐藏 **Memory Protection** 标签页，不给本包增加对 `anduinos-uresourced` 的硬依赖；
- 状态读取直接调用 `/usr/lib/anduinos-uresourced/helper status`（无需提权）；
- 写入与服务应用通过 `pkexec /usr/lib/anduinos-uresourced/helper set|reset|apply` 走 `anduinos-uresourced` 自带的 `com.anduinos.ResourcePolicy.configure` Polkit 动作，不把 `uresourced` 逻辑混入 `/usr/lib/anduinos-swapcontrol/helper`。

## 提权边界

所有 Swap/Zram/Zswap/sysctl 的 root 操作通过 `/usr/lib/anduinos-swapcontrol/helper` 和一个 polkit action。Helper
只接受固定语义的 Swapfile 操作，以及固定路径/固定 unit 的 Zram、Zswap、sysctl
操作。不得重新引入可向 `dd`、`rm`、`tee` 或 `systemctl` 透传任意参数的入口。
桌面资源保护变更则保持完全解耦，由 `/usr/lib/anduinos-uresourced/helper` 及其独立 polkit action 处理。

## 与 `anduinos-swap-config` 的关系

```text
GUI                                      anduinos-swap-config
──────────────────────────────────       ───────────────────────
读 /proc/swaps、/sys、resume 配置
管理兼容 /swapfile
写 /etc/default/anduinos-zram       →    setup-zram.sh
写 /etc/default/anduinos-zswap      →    setup-zswap.sh
systemctl restart vendor service    →    应用 Zram/Zswap 配置
```

GUI 首次持久化 Zram/Zswap 时继续清理旧 GUI 生成的 `/etc/systemd/system` unit。Vendor
service 固定由 `anduinos-swap-config` 安装在 `/usr/lib/systemd/system`。

## Glass Card v1.3 与零提权观测层

- **三分组语义侧栏**：侧栏按使用心智划分为 **Monitor**（`Overview`、`Memory Usage`）、**Configuration**（`Memory Compression`、`Disk Swap`，以及安装 `anduinos-uresourced` 时自动出现的 `Memory Protection`）与 **Tools**（`Stress Test`）。
- **Glass Card v1.3 Focus 极薄皮肤**（`src/glass.rs`）：仅使用官方 Libadwaita 公开 CSS 变量，禁止任何私有内部节点选择器与硬编码 `--accent-bg-color`，并由 `glass_css_obeys_v13_thin_skin_guardrails` 单元测试强制守护；设置 `ANDUINOS_ZERO_CSS=1` 时仍保持 100% 完整可用。
- **启动零 `pkexec`**：机箱拓扑（Laptop / Desktop / SoC / VM）、硬盘双进度条（上条 Swap + 下条 `gio::File::query_filesystem_info` 按 `st_dev` 去重防 Btrfs 子卷重复统计）、电池与风扇传感（`/sys/class/power_supply`、`/sys/class/hwmon`）以及进程内存榜（`/proc/<pid>/status` `VmRSS`/`VmSwap`）均通过零权限读取完成；仅当用户主动点击 **Unlock DIMM details** 时才通过 `pkexec` 调用一次 `dmidecode`。
- **硬件拓扑图与已知边界**（`src/widgets/hardware_map.rs`、`src/swap/hardware_topology.rs`）：
  - 画布实现 GTK4 `HeightForWidth` 自适应缩放，在不同窗口宽度下铺满卡片并保持清晰字号；
  - 解锁 `dmidecode` 后，`parse_dmidecode` 保留 SMBIOS Type 17 中的空槽位（`No Module Installed`），严格按物理顺序渲染（例如双通道 2/4 槽或 2 槽小主机居中布局）；
  - 桌面端插槽图最多绘制 4 个物理槽位（8 槽工作站/HEDT 顶部总容量与汇总准确，插槽示意仅展示前 4 槽）；
  - Linux 用户态无法获取物理页落在哪一根 DIMM 上，因此每根已插内存条内的 `Apps / ZRAM / Cache` 占比按系统总已用内存均匀分配展示。
- **精确内存口径（不破坏 `#49` 且不重复统计 ZRAM）**：`MemoryBreakdown::compute` 保持 `used = MemTotal - MemAvailable`，并将 ZRAM 实际占用的物理内存（`min(mem_used_total, used)`）从 `used` 中拆分出 `apps_active` 与 `zram_in_ram`，确保 `apps_active + zram_in_ram + buffers + cached + free == total` 字节级守恒。
