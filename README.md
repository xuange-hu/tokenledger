# tokenledger


[![ci](https://github.com/xuange-hu/tokenledger/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/xuange-hu/tokenledger/actions/workflows/ci.yml) [![v1](https://img.shields.io/badge/tag-v1-blue)](https://github.com/xuange-hu/tokenledger/releases/tag/v1)

LLM agent token/cost governance ledger。零依赖 Python 3.10+，text/json 双出口共用同一份 Report，任何结论都带证据行。

## 为什么存在

Cost model: (in*price_in + out*price_out)/1e6, prices overridable via config. / Runaway detection is a sliding window keyed by (agent, tool), not a global counter.

## 三步跑通

```bash
cd tokenledger
python -m pip install "tokenledger @ git+https://github.com/xuange-hu/tokenledger@v1"
python -m tokenledger --trace config/example-trace.jsonl --config config/example.json
python -m tokenledger --trace config/example-trace.jsonl --format json
python -m tokenledger --trace config/example-trace.jsonl --fail-on high
```

第一条命令输出：

```text
tokenledger report
  calls       : 2
  total cost  : $0.000825
  task task-alpha: $0.000825
  note: no budget breach or runaway loop detected; absence of findings is not proof of safety
  note: prices are indicative defaults; override with config.prices for your billing reality
```

## 输出

- text：人读报告，含每条 finding 的证据行与 note。
- json：机器消费，字段与 text 来自同一对象；`--fail-on` 控制 findings 退出码；解析或 I/O 错误固定退出 2。
- 零命中时强制输出 note："未命中不等于安全"。
- `--config` 指向缺失、非法 JSON 或非对象文件时记入 `errors` 并退出 2，不会静默忽略预算；配置里的非法数值（阈值、窗口、上限、价格表类型不对）回退到默认值。
- 时间戳统一归一到 UTC，naive 与带时区混写不会崩溃；非有限或负的 token 数按 0 处理。

## 设计要点

- Cost model: (in*price_in + out*price_out)/1e6, prices overridable via config.
- Runaway detection is a sliding window keyed by (agent, tool), not a global counter.
- Text and JSON are rendered from the same Report; no second selection logic.

## 许可

MIT
