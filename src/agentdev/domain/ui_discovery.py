"""Pure domain contracts and HTML signal extraction for Tier 0 `ui-discovery`."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from .runtime_env import AuditManifest, AuditScenarioSpec, AuthStepSpec

STATIC_EXTENSIONS = (".css", ".js", ".png", ".jpg", ".svg", ".ico", ".woff", ".woff2", ".json")
_SKIP_PATHS = frozenset({"/api", "/openapi.json", "/docs", "/redoc"})
_AUTH_TOKENS, _USER_TOKENS = ("/login", "/signin", "/auth"), ("email", "user", "username", "login")

def _s(d: Mapping[str, Any], k: str, default: str = "") -> str:
    return str(d.get(k) or "").strip() or default

def is_auth_path(path: str) -> bool:
    low = (path or "").strip().lower()
    return any(tok in low for tok in _AUTH_TOKENS)

def is_crawlable_route(path: str) -> bool:
    c = (path or "").strip()
    if not c or c.startswith(("#", "mailto:", "javascript:", "tel:", "data:")):
        return False
    low = urlsplit(c).path.lower() or "/"
    return low not in _SKIP_PATHS and not low.startswith(("/api/", "/docs/oauth2-redirect")) and not low.endswith(STATIC_EXTENSIONS)  # noqa: E501

def _norm(raw: str) -> str:
    p = urlsplit(raw).path or "/"
    return (p if p.startswith("/") else f"/{p}").rstrip("/") or "/"

@dataclass(frozen=True)
class DiscoveredAuthForm:
    action_url: str = ""
    method: str = "POST"
    kind: str = "form_login"
    username_field: str = ""
    password_field: str = ""
    pin_field: str = ""
    csrf_field: str = ""
    def to_dict(self) -> dict[str, str]:
        return asdict(self)
    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> DiscoveredAuthForm:
        return cls(_s(d, "action_url"), _s(d, "method", "POST").upper(), _s(d, "kind", "form_login"),  # noqa: E501
                   _s(d, "username_field"), _s(d, "password_field"), _s(d, "pin_field"), _s(d, "csrf_field"))  # noqa: E501

@dataclass(frozen=True)
class DiscoveredRoute:
    route: str
    final_url: str = ""
    status_code: int = 200
    title: str = ""
    requires_auth: bool = False
    redirected_to: str = ""
    auth_form: DiscoveredAuthForm | None = None
    hydration_selectors: tuple[str, ...] = ()
    nav_links: tuple[str, ...] = ()
    is_html: bool = True
    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "auth_form": self.auth_form.to_dict() if self.auth_form else None,
                "hydration_selectors": list(self.hydration_selectors), "nav_links": list(self.nav_links)}  # noqa: E501
    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> DiscoveredRoute:
        rf = d.get("auth_form")
        return cls(_s(d, "route", "/"), _s(d, "final_url"), int(d.get("status_code") or 0),
                   _s(d, "title"), bool(d.get("requires_auth")), _s(d, "redirected_to"),
                   DiscoveredAuthForm.from_dict(rf) if isinstance(rf, Mapping) else None,
                   tuple(str(x) for x in (d.get("hydration_selectors") or ())),
                   tuple(str(x) for x in (d.get("nav_links") or ())), bool(d.get("is_html", True)))

@dataclass(frozen=True)
class UiDiscoveryReport:
    base_url: str
    app_title: str = ""
    routes: tuple[DiscoveredRoute, ...] = ()
    discovered_auth_forms: tuple[DiscoveredAuthForm, ...] = ()
    suggested_audit_routes: tuple[str, ...] = ()
    def to_dict(self) -> dict[str, Any]:
        return {"base_url": self.base_url, "app_title": self.app_title,
                "routes": [r.to_dict() for r in self.routes],
                "discovered_auth_forms": [f.to_dict() for f in self.discovered_auth_forms],
                "suggested_audit_routes": list(self.suggested_audit_routes)}
    @classmethod
    def from_dict(cls, d: Mapping[str, Any] | None) -> UiDiscoveryReport:
        if not d:
            return cls(base_url="")
        return cls(_s(d, "base_url"), _s(d, "app_title"),
                   tuple(DiscoveredRoute.from_dict(r) for r in (d.get("routes") or ()) if isinstance(r, Mapping)),  # noqa: E501
                   tuple(DiscoveredAuthForm.from_dict(f) for f in (d.get("discovered_auth_forms") or ()) if isinstance(f, Mapping)),  # noqa: E501
                   tuple(str(r).strip() for r in (d.get("suggested_audit_routes") or ()) if str(r).strip()))  # noqa: E501

class _UiSignalParser(HTMLParser):
    def __init__(self, final_url: str) -> None:
        super().__init__(convert_charrefs=True)
        o = urlsplit(final_url)
        self._url, self._origin = final_url, (o.scheme.lower(), o.netloc.lower())
        self._in_title, self._title_parts = False, list[str]()
        self.links: list[str] = []
        self.selectors: list[str] = []
        self.forms: list[DiscoveredAuthForm] = []
        self._form: dict[str, str] | None = None
    def _sel(self, s: str) -> None:
        if s not in self.selectors and len(self.selectors) < 12:
            self.selectors.append(s)
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t, a = tag.lower(), {k.lower(): (v or "").strip() for k, v in attrs}
        if t == "title":
            self._in_title = True
        elif t == "main":
            self._sel("main")
        if a.get("id") in ("app", "root"):
            self._sel(f"#{a['id']}")
        if a.get("data-testid"):
            self._sel(f'[data-testid="{a["data-testid"]}"]')
        if "hx-get" in a:
            self._sel("[hx-get]")
        if t == "a" and a.get("href") and is_crawlable_route(a["href"]):
            u = urlsplit(urljoin(self._url, a["href"]))
            if not self._origin[1] or (u.scheme.lower(), u.netloc.lower()) == self._origin:
                nr = _norm(u.path)
                if is_crawlable_route(nr) and nr not in self.links:
                    self.links.append(nr)
        elif t == "form":
            self.finalize_form()
            self._form = {"action_url": urljoin(self._url, a.get("action") or self._url),
                          "method": (a.get("method") or "POST").upper(),
                          "username_field": "", "password_field": "", "pin_field": "", "csrf_field": ""}  # noqa: E501
        elif t == "input" and self._form is not None:
            it, name = a.get("type", "").lower(), a.get("name") or a.get("id") or ""
            hint = f"{name} {a.get('placeholder', '')}".lower()
            if it == "hidden" and "csrf" in name.lower():
                self._form["csrf_field"] = self._form["csrf_field"] or name
            elif it == "password":
                k = "pin_field" if "pin" in hint else "password_field"
                self._form[k] = self._form[k] or name
            elif "pin" in hint and it in ("", "text", "number", "tel"):
                self._form["pin_field"] = self._form["pin_field"] or name
            elif it in ("", "text", "email", "tel") and (it == "email" or any(x in hint for x in _USER_TOKENS)):  # noqa: E501
                self._form["username_field"] = self._form["username_field"] or name
    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False
        elif tag.lower() == "form":
            self.finalize_form()
    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
    def finalize_form(self) -> None:
        if self._form and (self._form["password_field"] or self._form["pin_field"]):
            k = "pin_entry" if self._form["pin_field"] and not self._form["password_field"] else "form_login"  # noqa: E501
            self.forms.append(DiscoveredAuthForm(kind=k, **self._form))
        self._form = None

def extract_html_ui_signals(html: str, *, route: str, final_url: str, status_code: int) -> DiscoveredRoute:  # noqa: E501
    """Parse HTML deterministically into a `DiscoveredRoute` without executing scripts."""
    p = _UiSignalParser(final_url)
    p.feed(html or "")
    p.finalize_form()
    nr, nf = _norm(route), _norm(final_url)
    redir, form = (nf if nf != nr else ""), (p.forms[0] if p.forms else None)
    return DiscoveredRoute(
        route=nr, final_url=final_url, status_code=status_code,
        title=" ".join("".join(p._title_parts).split()),
        requires_auth=status_code in (401, 403) or is_auth_path(redir) or bool(form),
        redirected_to=redir, auth_form=form, hydration_selectors=tuple(p.selectors),
        nav_links=tuple(p.links), is_html=True,
    )

def select_suggested_audit_routes(routes: Sequence[DiscoveredRoute], *, max_routes: int = 8) -> tuple[str, ...]:  # noqa: E501
    """Select unique HTTP 200 non-auth-redirect HTML routes (`/` first, capped)."""
    if max_routes <= 0:
        return ()
    ok = [r for r in routes if r.is_html and r.status_code == 200 and not is_auth_path(r.redirected_to)]  # noqa: E501
    ranked = [r for r in ok if r.route == "/"] + [r for r in ok if r.route != "/" and not r.requires_auth] + [r for r in ok if r.route != "/" and r.requires_auth]  # noqa: E501
    out: list[str] = []
    for item in ranked:
        if item.route not in out:
            out.append(item.route)
        if len(out) >= max_routes:
            break
    return tuple(out)

def merge_discovered_into_manifest(manifest: AuditManifest, report: UiDiscoveryReport) -> AuditManifest:  # noqa: E501
    """Non-destructively append discovered actors/scenarios using env-var placeholders only."""
    actors, seen_kinds = list(manifest.actors), {a.kind for a in manifest.actors}
    for f in report.discovered_auth_forms:
        if f.kind not in seen_kinds:
            actors.append(AuthStepSpec(kind="pin_entry", url=f.action_url, pin_env="AGENTDEV_AUDIT_PIN") if f.kind == "pin_entry" else AuthStepSpec(kind="form_login", url=f.action_url, username_env="AGENTDEV_AUDIT_USER", password_env="AGENTDEV_AUDIT_PASS"))  # noqa: E501
            seen_kinds.add(f.kind)
    scenarios, covered = list(manifest.scenarios), {_norm(s.route) for s in manifest.scenarios}
    by_route: dict[str, DiscoveredRoute] = {}
    for r in report.routes:
        if r.route not in by_route or (not by_route[r.route].hydration_selectors and r.hydration_selectors):  # noqa: E501
            by_route[r.route] = r
    for route in report.suggested_audit_routes:
        nr = _norm(route)
        if nr not in covered:
            slug = "home" if nr == "/" else re.sub(r"[^a-z0-9]+", "-", nr.strip("/").lower()).strip("-") or "page"  # noqa: E501
            dr = by_route.get(nr)
            scenarios.append(AuditScenarioSpec(name=f"discovered-{slug}", route=nr, actor="public", wait_for_selector=dr.hydration_selectors[0] if dr and dr.hydration_selectors else ""))  # noqa: E501
            covered.add(nr)
    return AuditManifest(manifest.app_name or report.app_title, manifest.expected_fingerprint, tuple(actors), tuple(scenarios))  # noqa: E501
