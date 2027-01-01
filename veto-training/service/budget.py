"""Current Trainer-owned storage. Model outputs have a separate per-run ceiling."""
import os
import shutil


def directory_bytes(root):
    if root.is_symlink() or root.is_junction():
        raise ValueError("训练目录不能是链接。")
    total = 0
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for item in entries:
                    if item.is_symlink() or item.is_junction():
                        raise ValueError("训练目录中存在链接，无法安全统计。")
                    if item.is_dir(follow_symlinks=False):
                        stack.append(item.path)
                    else:
                        try:
                            total += item.stat(follow_symlinks=False).st_size
                        except FileNotFoundError:
                            # Atomic publication may retire a temporary file during the scan.
                            continue
        except FileNotFoundError:
            continue
    return total


class Storage:
    HEADROOM = 8_000_000
    CAPACITY_WARNING = "训练数据、报告和服务文件的当前占用加上本次写入与预留已达上限。请在服务页查看用量。"

    def __init__(self, root, state, datasets, config):
        self.root = root
        self.state = state
        self.datasets = datasets
        self.reports = root / "work/training-evaluations"
        self.config = config

    def usage(self):
        state = directory_bytes(self.state)
        datasets = directory_bytes(self.datasets)
        reports = directory_bytes(self.reports)
        return {"usedBytes": state + datasets + reports, "stateBytes": state, "datasetBytes": datasets,
                "reportBytes": reports, "limitBytes": self.config.get("accounting", {}).get("limitBytes"),
                "stateLimitBytes": self.config["stateLimitBytes"], "modelLimitBytes": self.config["modelLimitBytes"],
                "headroomBytes": self.HEADROOM}

    def snapshot(self):
        try:
            usage = self.usage()
            if self.at_capacity(usage):
                usage["warning"] = self.CAPACITY_WARNING
            return usage
        except (OSError, ValueError):
            return {"error": "无法统计训练目录，请检查目录权限和链接。"}

    def at_capacity(self, usage, additional=0):
        limit = usage["limitBytes"]
        return limit is not None and usage["usedBytes"] + additional + self.HEADROOM >= limit

    def require(self, *, data_bytes=0, state_bytes=0, output=None, destination=None):
        try:
            usage = self.usage()
            if self.at_capacity(usage, data_bytes + state_bytes):
                raise ValueError(self.CAPACITY_WARNING)
            if usage["stateBytes"] + state_bytes > usage["stateLimitBytes"]:
                raise ValueError("训练服务运行目录空间不足，请在服务页查看用量。")
            required = {}
            for target, size in ((self.state, state_bytes), (self.root, data_bytes)):
                required[target.anchor] = required.get(target.anchor, 0) + size
            if output is not None:
                if directory_bytes(output) > usage["modelLimitBytes"]:
                    raise ValueError("本轮模型输出额度已用完。")
                destination = output
            if destination is not None:
                required.setdefault(destination.resolve().anchor, 0)
            for volume, size in required.items():
                free = shutil.disk_usage(volume).free
                needed = size + self.config["reserveBytes"]
                if free < needed:
                    raise ValueError(f"{volume} 可用空间不足。剩余 {free:,} 字节，本次写入和预留至少需要 {needed:,} 字节。")
        except OSError as error:
            raise ValueError("无法读取训练目录或目标磁盘，请检查目录权限和磁盘连接。") from error

    def volumes(self):
        result = {}
        for volume in self.config["volumes"]:
            try:
                result[str(volume)] = shutil.disk_usage(volume).free
            except OSError:
                result[str(volume)] = None
        return result
