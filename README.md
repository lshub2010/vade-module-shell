# shell module

[主项目](https://github.com/lshub2010/Vade) · [配对与部署](https://github.com/lshub2010/Vade/blob/dev_gingshan/docs/DEPLOYMENT.zh-CN.md) · [下载与校验](https://github.com/lshub2010/Vade/releases)

本分支面向 **Vade 0.10.0**。安装同次构建的 `vade-sdk==0.10.0` 和
`shell-module==1.0.0+sdk0100`，再运行 `python -m shell_module --check` 核对清单。
清单中的模块功能版本仍为 `1.0.0`。连接 Core 还需要匹配的协议库和 SDK 的 `core` 可选依赖。

在白名单工作目录内执行**单个命令**，不经过 shell。模块的价值不在 `exec`，
而在四条边界：**cwd**（越界拒绝）、**无 shell**（管道/拼接拒绝而不是当参数传下去）、
**时间**（超时杀整个进程组并返回 `timed_out`）、**大小**（stdout+stderr 合计 48 KiB，
含 JSON 信封；超出部分边读边丢，绝不因写满管道而卡死）。

本模块独立开发、测试和部署。业务实现只在本仓，跨模块协作由 Core 路由，不直接调用其他模块。
`--check` 是本地清单检查，不证明联网或审批已通过；`--standalone` **不经过 Core 审批**，仅对受信输入使用。

## 工具

| 工具 | 签名 | 结果 | risk | idempotent |
|---|---|---|---|---|
| `shell_exec` | `shell_exec(command: str, timeout_s: int = 30, cwd: str = ".")` | `{exit_code, stdout, stderr, truncated, timed_out}` | **high** | **false** |
| `shell_which` | `shell_which(name: str)` | `{path}`（未找到为 `null`） | low | true |

`shell_exec` 的返回约定：

- `exit_code`：子进程退出码。**非零不是错误**，是一次正常返回；只有"没能启动"
  或"参数不合法"才是错误。
- `stdout` / `stderr`：UTF-8 文本，非法字节替换为 `U+FFFD`（命令可能输出二进制，
  这不是失败的理由）。
- `truncated`：任一流被截断时为 `true`——单流超过自己的一半（24 KiB）、双流合计
  超过 48 KiB、或 JSON 转义后超预算，都算。此时命令**仍然跑完了**，只是返回的
  副本变短。
- `timed_out`：**总是存在**。超时为 `true`，此时 `exit_code` 是 `-9`（SIGKILL）。
  超时不抛错——模型需要看到"它没跑完"，而不是一个看不出发生什么的异常。

`shell_which` 回答的是"`shell_exec` 会用哪个二进制"，因此和 `shell_exec` 用同一条
受信系统目录：`{path: null}` 表示该目录中没有可执行的同名文件，这是关于主机的事实，不是调用失败。

## 安全模型

### 1. cwd 白名单

```bash
SHELL_ROOTS=/data/workspace:/srv/scratch   # ':' 分隔，按声明顺序匹配
SHELL_DATA_DIR=/data/workspace             # 未设置 SHELL_ROOTS 时的默认根
```

- **每次调用**重新读环境变量并 `resolve()` 根（根本身可以是软链）。
- 两个都没设 → 所有 `shell_exec` 都 `PERMISSION_DENIED`（fail closed）。
- 相对 `cwd` 相对**第一个**根解释；`""` / `"."` / `"./"` 都是第一个根。
- 判断用 `Path.resolve()` + `Path.is_relative_to`，**不用字符串前缀**：
  `/data/ws-evil` 不会骗过 `/data/ws`（`test_sibling_with_the_same_prefix_is_denied`）。
- 越界判断在存在性判断**之前**：根外一个不存在的路径返回 `PERMISSION_DENIED`，
  而不是 `NOT_FOUND`——错误信息不能变成"根外什么存在"的探针。

> **cwd 是起点，不是牢笼。** 命令自己仍可 `cd ..`、仍可读它 uid 能读的任何文件。
> 容器只是隔离的一部分：使用低权限 uid 10001、只读根文件系统，离线运行时可加 `--network=none`。
> 本模块不会假装自己比这更强。

### 2. 不经过 shell

命令字符串用 `shlex.split`（POSIX 规则）拆成 argv，再 `Popen(argv)`——
不用 `shell=True`，但被调用的程序仍可能解释参数或读写文件。这里**拒绝** shell 语法，而不是
把 `|` 当成普通参数传下去：

| 写法 | 结果 |
|---|---|
| `ls \| grep x`、`a; b`、`a && b`、`a &` | `INVALID_ARGUMENT` |
| `>`、`<` 重定向 | `INVALID_ARGUMENT` |
| `$(...)`、反引号 | `INVALID_ARGUMENT` |
| 未加引号的 `$HOME` | `INVALID_ARGUMENT`（我们不做展开，静默当字面量会误导） |
| `'a|b;c'`（引号内） | 合法，是一个普通参数 |
| `"$HOME"`（双引号内） | `INVALID_ARGUMENT`（shell 本会展开，我们不会） |
| `echo *` | 合法，输出字面量 `*`（不做 glob） |

扫描器是引号感知的：单引号内一切按字面量处理，所以 `grep 'a|b'` 这种正常参数
不会被打扰。代价是 `sh -c "..."` 也被拒绝（`sh` 会把所有元字符带回来）——需要
多步动作时，把脚本文件放进根目录里再执行它，这是本版有意的边界。

### 3. 子进程环境

子进程**不继承**本进程的环境。它只拿到：

```
PATH（固定 /usr/bin:/bin，不继承父进程）
HOME=cwd   TMPDIR=cwd   TERM=dumb   LANG/LC_ALL/TZ（若设置）
```

理由：命令不能靠 `env` 读到 `MODULE_KEY_PATH`、`CORE_PUBLIC_KEY` 或任何 `SHELL_*`；
`HOME`/`TMPDIR` 指向解析后的 cwd，所以 `~/.cache` 和 `mktemp` 落在沙箱里。
PATH 里永远没有空串 / `.`，否则沙箱内一个同名文件就能顶替真命令。

### 4. 超时与进程组

`timeout_s` 必须是整数，范围 `[1, 120]`（`true`、`"5"`、`1.5` 都拒绝）。

子进程用 `start_new_session=True` 启动，因此自己是一个进程组组长。超时后
`os.killpg(pid, SIGKILL)`——终止仍在该组中的后代；不保证清理自行离组的进程。
`test_timeout_also_reaps_a_grandchild` 覆盖这条。

杀完最多等 5 秒；然后对两个读线程做**有界 join**（5 秒）。如果某个逃出进程组的
孙进程还握着管道，调用也必须返回——"输出停了"不能变成"调用挂了"。

### 5. 输出预算

| 上限 | 值 | 行为 |
|---|---|---|
| stdout + stderr 合计 | 48 KiB | 一个预算，两个流共用；`truncated=true` |
| 其中单个流 | 24 KiB | 固定一半，超出的字节边读边丢 |
| 整个 JSON 结果 | 48 KiB | 转义之后再量一遍（`MAX_RESULT_BYTES`） |
| 命令字符串 | 32 KiB | `PAYLOAD_TOO_LARGE` |

**为什么是 48 KiB**：v1 一帧明文 65519 字节（`FRAME_PLAINTEXT_BYTES`）且没有分片。
两个流各 64 KiB 时，单个流的 JSON 包装就已经超帧——这样的结果不是"长"，是
**发不出去**，transport 会以 `PAYLOAD_TOO_LARGE` fatal 断链。预算把信封也算进去，
剩下约 16 KiB 给 RPC 字段、错误/耗时字段和 Noise tag。

**两个流固定各一半**：24576 字节一份，**不按"谁先到谁多拿"分配**——那会让同一条
命令在不同运行里返回不同的字节。预算守恒，不因为另一个流短就变多。

**转义会改变大小**：`\n` 在 JSON 里占两个字节，被替换的非法字节占三个。所以
24 KiB + 24 KiB 的裸字节不等于 48 KiB 的 JSON。`_fit_result` 按 SDK 真正的序列化
方式（`ensure_ascii=False, separators=(",", ":")`）量整个结果：装得下就原样返回；
装不下就**把每个流各自钉在自己那一半（含信封）以内**——超出的二分截断，本来就在
半份之内的流整条保留。`truncated` 因此有三个来源——单流超配额、双流合计超预算、
转义后超预算——任一成立就是 `true`。

**截断之后仍然读到 EOF**：管道被读空、多余字节丢弃。若在配额处停止读取，子进程
会写满管道后永久阻塞，`wait()` 就再也不会返回。`test_a_flooding_command_still_finishes`
用 4 MB 输出钉住这条（并且断言耗时正常，不是"刚好没超时"）。

### 6. 命令白名单（默认拒绝）

```bash
SHELL_ALLOWLIST=echo       # 只允许一个经审核的程序名
# 多项用逗号分隔，仍兼容系统路径分隔符（POSIX 上为冒号）。
```

- `SHELL_ALLOWLIST` 为空、仅有空白/分隔符或未设置时，`shell_exec` 和 `shell_which`
  均返回 `PERMISSION_DENIED`。Core 审批不能替代本地白名单。老版本从空配置升级时须先核对实际所需命令。
- 建议用裸程序名（例如 `echo`）；为兼容历史调用，`shell_exec` 也把传来的路径仅作为名称标签，既不访问也不执行该路径。`shell_which` 仍只接受裸名。两个工具都只在固定的 `/usr/bin`、`/bin` 中选取同一经批准的绝对可执行路径；不会按请求里的路径、工作目录或继承的 PATH 查找。不同候选无法唯一确定时拒绝。
- 迁移：白名单可以写裸名，也可以写这两个系统目录下的完整条目以限制查找范围；其他自定义目录不能授权。旧部署若依赖自定义 PATH 或自定义目录需重新审核，现在不会自动执行该目录内的程序。历史 M2 设计提到前缀通配，实际模块和本候选均仅支持精确条目，不实现通配。默认仍拒绝，不要为迁移扩大白名单。
- 部署者必须使可执行文件、系统目录及其路径祖先不可由模块账户或不受信任的用户修改；以非 root 用户在只读程序镜像中运行。模块会拒绝可被本账户写入的目标或目录，以及组/其他用户可写的目标或目录。模块不会验证所有者身份、所有祖先目录、系统符号链接的部署完整性或文件签名。它绑定的是操作系统中经审核运维的程序路径，不是对程序字节、依赖或系统更新的验证；不能保证该约束的环境应保持白名单为空。
- **白名单不是沙箱**。它不限制参数、程序内部行为或操作系统权限。只开放必要的、可信的程序名；
  不要用通用解释器替代逐项授权。用低权限账户、隔离的运行环境和 Core 审批约束真实操作。

### 7. 错误码与信息

| 码 | 何时 |
|---|---|
| `INVALID_ARGUMENT` | 参数类型不对（含 `bool` 冒充 int）、命令含 NUL/空、含 shell 语法、引号不闭合、`timeout_s` 越界、cwd 存在但不是目录、`which` 传了路径 |
| `PERMISSION_DENIED` | 未配置根、cwd 越界（`..` / 绝对路径 / 软链）、命令不在 `SHELL_ALLOWLIST`、命令不可执行、OS 权限拒绝 |
| `NOT_FOUND` | cwd 不存在、命令在 PATH 中找不到 |
| `PAYLOAD_TOO_LARGE` | 命令字符串 > 32 KiB |
| `INTERNAL` | 未归类的启动失败（只带 `strerror`，不带路径） |

**错误信息里没有绝对路径**：越界错误连调用方给的路径都不回显；`NOT_FOUND` /
`INVALID_ARGUMENT` 只带**相对根**的 cwd（根显示为 `"."`）。环境变量也从不进入
错误文本。`test_errors_never_leak_absolute_paths` /
`test_error_messages_do_not_contain_the_environment` 钉住这两条。

## Frame ceiling（部署前必读）

v1 传输**没有分片**，一帧明文上限 65519 字节（`FRAME_PLAINTEXT_BYTES`），
`limits.max_payload` 也就报到 65519。本模块的结果预算 `MAX_RESULT_BYTES = 48 KiB`
是**按整个 JSON 结果**量的：stdout + stderr + 信封之后仍留约 16 KiB 给 RPC 字段、
错误/耗时字段和 Noise tag。

所以在 core 后面部署**不需要另外调小输出**：`shell_exec` 的结果一定能装进一帧，
装不下的部分在模块里就被截断并标 `truncated=true`，而不是让 transport 在
`payload > 65519` 时 fatal 断链。需要更多输出时，由操作者安排独立、获准的文件读取流程。
模块不直接调用其他模块。

`--standalone` 不经过 transport，但预算不变——阈值不随部署方式变化，`truncated`
的语义在哪里都一致。

## 布局

```
vade-module-shell/
├── manifest.json            generated — never hand-edited
├── pyproject.toml
├── src/shell_module/
│   ├── tools.py             pure functions, stdlib only, no SDK import
│   └── server.py            ModuleApp + ToolSpec, only forwards
├── tests/test_tools.py      runs without vade-sdk installed
├── tests/test_server.py     skipped when vade-sdk is missing
├── Dockerfile               build from this module repository
└── data/                    module key lives here (gitignored, volume it)
```

`tools.py` 不 import `vade_sdk`（AST 测试钉住），所以工具可以在没有 SDK 的机器上
写完、审完、测完；`server.py` 不碰路径、不碰进程，只做
`ToolFailure → ToolError` 的翻译。`ToolSpec` 由 SDK 从函数签名生成 JSON Schema ——
签名就是 schema，默认值直接进 manifest。

`concurrency="pooled"` + `max_concurrency=2`：构建和探测可以并行，但共享 cwd 的
副作用不会无限放大；`shell_exec` 不是幂等的。每个调用仍受自己 120 秒上限约束。

## 运行

```bash
# 在本模块独立仓内用自己的 Python 3.12 虚拟环境。../wheels 只放一个
# 经校验且符合 pyproject.toml 版本约束的 SDK wheel，不能用 Core 的 venv。
python -m pip install ../wheels/vade_sdk-*.whl -e '.[core]'
python -m pip check
python -m pip install pytest pytest-asyncio

python -m pytest tests -q -rs
python -m shell_module --check     # exit 0，并把 manifest 打到 stdout

# 仅本机受信输入，使用独立的空工作目录；不经过 Core。
workdir="$(mktemp -d)"
SHELL_ROOTS="$workdir" SHELL_ALLOWLIST=echo \
  python -m shell_module --standalone shell_exec --args '{"command":"echo hello"}'
# exit 0，stdout 为 "hello\n"

SHELL_ROOTS="$workdir" SHELL_ALLOWLIST= \
  python -m shell_module --standalone shell_which --args '{"name":"echo"}'
# 预期失败：PERMISSION_DENIED，空白名单不放行查询。
rmdir "$workdir"
```

`manifest.json` 由同一条生成路径产出（`--print-manifest` / `--check` /
`module/register` 共用一个函数）：

```bash
PYTHONPATH=src python -m shell_module --print-manifest > manifest.json
PYTHONPATH=src python -m shell_module --print-manifest | diff - manifest.json   # 空
```

连接 Core 还需要同构建、同平台的 C-01 绑定目录（`vade_protocol.py` 与配套原生库）在 `PYTHONPATH`。
先将**本实例**公钥加入 Core 白名单，妥善保存对应的 `MODULE_KEY_PATH`；设置可信的 `CORE_PUBLIC_KEY`
（Noise 公钥，64 位十六进制）及 `VADE_CORE_URL`（证书受信、主机名匹配的 `wss://` 地址）。
不要用浏览器配对码、管理员令牌或 TLS 指纹替代公钥。

```bash
CORE_PUBLIC_KEY="${CORE_PUBLIC_KEY:?}" MODULE_KEY_PATH=data/module.key \
  SHELL_ROOTS=/data/workspace SHELL_ALLOWLIST=echo \
  python -m shell_module --core "${VADE_CORE_URL:?}"
```

## 容器

在**本模块仓库根目录**构建，不依赖 Core 的源码树。使用全新的 `dist/container`，只放一个
满足 `pyproject.toml` 约束且已核验的 SDK wheel，以及经审核的目标 Linux 架构依赖。
下例在目标架构的 Linux Docker 主机上执行（POSIX shell）：

```bash
set -eu
mkdir -p dist
mkdir dist/container
cp ../wheels/vade_sdk-*.whl dist/container/
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/dist/container:/wheels" \
  python:3.12-slim python -m pip download --no-cache-dir --only-binary=:all: \
  -d /wheels 'setuptools>=68' wheel packaging 'websockets>=13' 'cryptography>=42'
docker build -t vade-shell:local .
docker run --rm --network=none vade-shell:local --check
```

**可选：用已核验的一对发行 wheel 构建。** 默认源码构建仍遵守 `pyproject.toml`，不能仅替换为不兼容的新版 SDK。
如已有配套发行制品，用全新的 `dist/container`，放入上述依赖 wheel，以及同批的一个 `vade_sdk-*.whl`
和一个 `shell_module-*.whl`。当前检出的 `manifest.json` 必须与发行模块一致。
从独立可信的核验记录取得两份小写 SHA-256，不要把待验证文件的自算值当作信任依据。
此模式直接安装这对 wheel，不修改源码版本或跳过依赖检查。摘要缺失/错误、依赖不匹配、清单不一致都会停止构建。

```bash
docker build --build-arg VADE_SDK_SHA256="${VADE_SDK_SHA256:?}" \
  --build-arg VADE_MODULE_SHA256="${VADE_MODULE_SHA256:?}" -t vade-shell:pair .
docker run --rm --network=none vade-shell:pair --check
```

下载步骤要访问软件源；镜像中的 pip **只使用本地 wheel**。镜像自带 SDK，入口直接接收模块参数。
联机时给每个实例挂独立持久卷 `/data`（uid 10001 可写，保留 `/data/module.key`），将匹配的 Linux
C-01 绑定目录只读挂到 `/opt/vade-protocol`。运行时传入 `CORE_PUBLIC_KEY` 和 `--core wss://…`，
不要在构建上下文放 Core 配置、实例私钥或凭据。裸进程与容器的真实调用一致性须另验。

`SHELL_DATA_DIR` 和 `SHELL_ROOTS` 默认是 `/data/workspace`。这只限制起始目录，**不是沙箱**。
镜像默认空白名单；联机也要显式授予最小集合，例如 `-e SHELL_ALLOWLIST=echo`。
按需配置只读根文件系统、进程数和内存限制；离线测试禁网，接 Core 则严格限制出站。
不要把宿主机凭据、控制套接字或无关目录挂进容器。

## 已知限制（有意为之）

1. **没有管道**。`a | b` 被拒绝。多步动作用根目录里的脚本。
2. **没有 `sh -c`**。它会带回所有元字符；同样用脚本。
3. **没有 stdin**。子进程的 stdin 是 `/dev/null`，不会挂住等待输入。
4. **cwd 不是沙箱**（见 §1）。隔离靠容器。
5. **同步工具无法被 core 真正取消**：`tools/cancel` 只是标记，进程会跑到自己的
   超时（≤120 秒）。这是 SDK 对同步工具的既有语义，不是本模块的例外。
6. **输出不是流式**：拿不到"还没结束时的输出"，只有结束时的一段快照。

## 两条不变量

1. `tools.py` 零 SDK import（AST 测试），`server.py` 零业务逻辑。
2. 每个 `shell_exec` 在 spawn 之前一定走完 `split_command()` → `_check_allowed()`
   → `resolve_cwd()`；没有任何一条路径能跳过 cwd 检查。
