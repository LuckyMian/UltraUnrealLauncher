"""将 CIM 数据整理为适合查看和复制的纯文本报告。"""

from datetime import datetime


def text(value) -> str:
    return str(value).strip() if value is not None and str(value).strip() else "未提供"


def size(value) -> str:
    try:
        return f"{int(value) / 1024 ** 3:.2f} GiB"
    except (TypeError, ValueError):
        return "未提供"


SECTIONS = (
    ("computer", "计算机", (("Name", "名称"), ("Manufacturer", "制造商"), ("Model", "型号"), ("TotalPhysicalMemory", "物理内存总量"))),
    ("system", "操作系统", (("Caption", "系统"), ("Version", "版本"), ("BuildNumber", "内部版本"), ("OSArchitecture", "架构"))),
    ("cpu", "处理器 CPU", (("Name", "型号"), ("Manufacturer", "制造商"), ("NumberOfCores", "核心数"), ("NumberOfLogicalProcessors", "逻辑处理器数"), ("MaxClockSpeed", "最大频率 MHz"), ("ProcessorId", "处理器 ID"))),
    ("gpu", "显卡 GPU", (("Name", "名称"), ("VideoProcessor", "芯片"), ("AdapterRAM", "显存（WMI 报告值）"), ("DriverVersion", "驱动版本"), ("PNPDeviceID", "设备 ID"))),
    ("memory", "内存条", (("DeviceLocator", "插槽"), ("Manufacturer", "制造商"), ("PartNumber", "型号"), ("Capacity", "容量"), ("Speed", "标称速率 MT/s"), ("ConfiguredClockSpeed", "配置速率 MT/s"), ("SerialNumber", "序列号"))),
    ("disks", "物理磁盘", (("Model", "型号"), ("Size", "容量"), ("InterfaceType", "接口（WMI 报告值）"), ("MediaType", "介质类型"), ("SerialNumber", "序列号"))),
    ("board", "主板", (("Manufacturer", "制造商"), ("Product", "型号"), ("SerialNumber", "序列号"))),
    ("bios", "BIOS", (("Manufacturer", "制造商"), ("SMBIOSBIOSVersion", "版本"), ("SerialNumber", "序列号"))),
    ("identity", "设备标识", (("UUID", "设备 UUID"),)),
    ("network", "物理网络适配器", (("Name", "名称"), ("MACAddress", "MAC 地址"), ("NetEnabled", "已启用"), ("Speed", "连接速率 bit/s"))),
)


def format_report(data: dict) -> str:
    lines = ["本机硬件设备信息", f"采集时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
             "数据来源：Windows CIM / WMI", ""]
    for key, title, fields in SECTIONS:
        lines.append(f"【{title}】")
        devices = data.get(key) or []
        if isinstance(devices, dict):
            devices = [devices]
        if not devices:
            lines.append("未检测到设备或无法读取")
        for index, device in enumerate(devices, 1):
            if len(devices) > 1:
                lines.append(f"  设备 {index}")
            for field, label in fields:
                value = device.get(field)
                if field in {"TotalPhysicalMemory", "AdapterRAM", "Capacity", "Size"}:
                    value = size(value)
                elif isinstance(value, bool):
                    value = "是" if value else "否"
                lines.append(f"  {label}：{text(value)}")
        lines.append("")
    lines.append("说明：WMI 显存字段可能无法准确表示 4 GiB 及以上显存；设备缺失字段显示为“未提供”。")
    if data.get("errors"):
        lines.extend(["", "【部分信息读取失败】", *data["errors"]])
    return "\n".join(lines)
