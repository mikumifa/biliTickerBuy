from pathlib import Path
import os
from html import escape


def appearance(default_icon):
    title = os.getenv("BTB_UI_TITLE", "").strip()[:80] or "biliTickerBuy"
    icon = Path(os.getenv("BTB_UI_ICON", "") or default_icon).expanduser()
    if not icon.is_file() or icon.suffix.lower() != ".ico":
        icon = Path(default_icon)
    css = GREEN if os.getenv("BTB_THEME") == "green" else None
    return escape(title), str(icon), css


GREEN = """
:root,body .gradio-container {
  --brand-primary: #205c48;
  --brand-primary-hover: #174636;
  --brand-primary-light: #e4f2e9;

  --bg-page: #f2f6f2;
  --bg-surface: #ffffff;
  --bg-secondary: #eaf1e9;
  --bg-input: #edf3ed;
  --bg-terminal: #f0f5ef;

  --text-primary: #172a23;
  --text-secondary: #4c6457;
  --text-tertiary: #61786a;
  --text-inverse: #ffffff;

  --border-default: rgba(32, 92, 72, 0.1);
  --border-hover: rgba(32, 92, 72, 0.2);
  --border-focus: rgba(32, 92, 72, 0.4);

  --semantic-success-text: #2f5d3e;
  --semantic-success-bg: rgba(47, 93, 62, 0.08);
  --semantic-success-ring: rgba(47, 93, 62, 0.2);

  --semantic-warn-text: #9c5b14;
  --semantic-warn-bg: rgba(156, 91, 20, 0.08);
  --semantic-warn-ring: rgba(156, 91, 20, 0.2);

  --semantic-error-text: #c0392b;
  --semantic-error-bg: rgba(192, 57, 43, 0.08);
  --semantic-error-ring: rgba(192, 57, 43, 0.2);

  --semantic-brand-text: #205c48;
  --semantic-brand-bg: rgba(32, 92, 72, 0.08);
  --semantic-brand-ring: rgba(32, 92, 72, 0.2);

}
"""
