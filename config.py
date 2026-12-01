# -*- coding: utf-8 -*-
"""讀 strategies.yaml。只用標準庫：解析本專案用的簡單 YAML 子集
（accounts: 下的 - id / key: value / params: 下的縮排 key: value）。
不依賴 PyYAML，以免 GitHub Actions 安裝失敗。"""
import os


def _scalar(s):
    s = s.strip()
    if s.startswith(('"', "'")) and s.endswith(s[0]):
        return s[1:-1]
    if s.lower() in ("null", "~", "none"):
        return None
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        return s


def load_accounts(path=None):
    path = path or os.path.join(os.path.dirname(__file__), "strategies.yaml")
    accounts = []
    cur = None
    in_params = False
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\n")
            if not line.strip() or line.strip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            text = line.strip()
            if text.startswith("- id:"):
                cur = {"params": {}}
                cur["id"] = _scalar(text[len("- id:"):])
                accounts.append(cur)
                in_params = False
                continue
            if cur is None:
                continue
            if text == "params:":
                in_params = True
                continue
            if ":" in text:
                k, v = text.split(":", 1)
                k, v = k.strip(), v.strip()
                if in_params and indent >= 6:
                    cur["params"][k] = _scalar(v)
                elif indent == 4:
                    in_params = False
                    cur[k] = _scalar(v)
    for a in accounts:
        if "params" not in a:
            a["params"] = {}
    return accounts
