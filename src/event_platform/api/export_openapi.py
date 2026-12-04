"""导出 OpenAPI 契约到 docs/openapi.json。

接口发生变更后手动运行并提交，作为消费方（上层瓦片服务等）的正式契约；
配合 openapi-diff 等工具可检测破坏性变更。等价于 protobuf 仓库中
.proto 文件的版本化管理。

用法（项目根目录）：
  uv run python -m event_platform.api.export_openapi
"""

import json
from pathlib import Path
from typing import Any

from .main import app

DEFAULT_OUT = Path("docs") / "openapi.json"


def export(out: Path = DEFAULT_OUT) -> Path:
    schema: dict[str, Any] = app.openapi()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def main() -> None:
    out = export()
    schema = json.loads(out.read_text(encoding="utf-8"))
    print(f"OpenAPI 契约已导出: {out}（{schema['openapi']}，{len(schema['paths'])} 个路径）")


if __name__ == "__main__":
    main()
