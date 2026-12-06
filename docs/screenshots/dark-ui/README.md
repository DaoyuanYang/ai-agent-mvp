# Dark UI mode — visual evidence

Captured from the running web app on 2026-12-05 for the dark-mode change.

- **Before** (`before/`): base revision `fa9a2af`, light theme. The base revision has no dark mode, so there is no before-dark series.
- **After light** (`after-light/`): the change applied, light theme; compare with `before/` to check for light-mode regressions.
- **After dark** (`after-dark/`): the change applied, dark theme (the new capability).

Capture details:

- Viewport 1440 × 900 (the compare page is captured full-page); locale zh-CN; system color scheme light.
- Routes: `/login`, `/`, `/customers`, `/compare?names=…`, `/approvals`, `/knowledge`, `/ops`, `/chat` (same scenario for every series).
- The app was driven with a **synthetic demo dataset** (fictional customers, approvals, documents, sessions and metrics) supplied through browser-level API fixtures. No production customer data, Feishu content or credentials are included.
