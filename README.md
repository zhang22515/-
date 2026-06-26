# VL53L8 TOF Viewer

VL53L8 TOF Viewer 是一个用于 VL53L8 / VL53L8CX 多区域激光测距调试的 Windows 上位机。它通过串口接收一行一帧的文本数据，自动识别 `4x4` 或 `8x8` 分辨率，并用热力图显示每个区域的距离和 `target_status`。

本工具最初用于逐飞 CYT4 天空端调试，但协议是普通文本格式，其他单片机平台也可以直接复用。

## 功能

- 自动识别 `res=16` 为 `4x4`，`res=64` 为 `8x8`。
- 每个格子显示区域编号、距离 mm 和 `target_status`。
- 无效点显示灰色，近距离偏暖色，远距离逐渐偏冷色。
- 侧栏显示中心融合距离、有效中心点数、接收 FPS、帧计数、校验错误、解析错误和最近原始帧。
- 支持串口号刷新、波特率选择、连接/断开、暂停和清屏。
- 严格校验 XOR checksum，校验失败帧会被丢弃。

## 预览

### 4x4

![4x4 preview](assets/vl53l8_4x4_preview.png)

### 8x8

![8x8 preview](assets/vl53l8_8x8_preview.png)

## 安装运行

需要 Windows + Python 3。

```bash
pip install -r requirements.txt
python vl53l8_tof_viewer.py
```

如果要打包为单文件 exe：

```bash
pip install pyinstaller -r requirements.txt
pyinstaller --noconfirm --clean --onefile --windowed --name VL53L8_TOF_Viewer vl53l8_tof_viewer.py
```

打包完成后，exe 会生成在：

```text
dist/VL53L8_TOF_Viewer.exe
```

## 串口打印格式

上位机接收协议固定为一行一帧：

```text
$VL53L8,seq,res,center,valid,s0..sN-1,d0..dN-1*CS\r\n
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `$` | 帧起始符，不参与校验 |
| `VL53L8` | 固定帧头 |
| `seq` | 递增帧号 |
| `res` | 区域数量，只支持 `16` 或 `64` |
| `center` | 中心区域融合距离，单位 mm |
| `valid` | 参与中心融合的有效中心点数量 |
| `s0..sN-1` | 每个区域的 `target_status` |
| `d0..dN-1` | 每个区域的距离，单位 mm |
| `*` | 校验分隔符 |
| `CS` | 两位十六进制 XOR 校验 |
| `\r\n` | 行结束符 |

其中 `N = res`。因此：

- `4x4` 模式：`res=16`，后面有 16 个 status 和 16 个 distance。
- `8x8` 模式：`res=64`，后面有 64 个 status 和 64 个 distance。

`target_status` 中，`5` 和 `9` 通常表示有效测距；其他状态在界面中按无效点显示。距离无效值建议使用 `8192`。

## 校验算法

`CS` 是 `$` 与 `*` 之间所有字符的逐字节 XOR，结果用两位大写十六进制输出。

示例 Python 校验函数：

```python
def xor_checksum(payload: str) -> int:
    checksum = 0
    for char in payload:
        checksum ^= ord(char)
    return checksum
```

如果 payload 为：

```text
VL53L8,1,16,610,4,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,600,610,620,630,640,650,660,670,680,690,700,710,720,730,740,750
```

最终串口输出应为：

```text
$VL53L8,1,16,610,4,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,600,610,620,630,640,650,660,670,680,690,700,710,720,730,740,750*5D
```

实际发送时请以 `\r\n` 结尾。

## 单片机端打印示例

下面是伪代码示例，展示推荐的调用节奏：

```c
debug_init();
vl53l8_init();

while(1)
{
    vl53l8_get_distance();

    // 调试时再打开打印；飞行时不建议每帧 printf。
    vl53l8_printf_raw_frame();
}
```

4x4 @ 50Hz 时，每 20ms 一帧。若切到 8x8 或需要高频打印，建议把串口波特率提高到 `230400` 或更高，或者降低打印频率。

## 协议解析规则

上位机会丢弃以下帧：

- 不以 `$VL53L8,` 开头。
- 缺少 `*CS`。
- `CS` 不是合法十六进制。
- XOR 校验失败。
- `res` 不是 `16` 或 `64`。
- 字段数量不是 `5 + 2 * res`。
- status 或 distance 中存在无法转换为整数的字段。

## License

MIT License
