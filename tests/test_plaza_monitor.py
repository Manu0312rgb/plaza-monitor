import asyncio
import http.cookies
import http.server
import json
import logging
import socketserver
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import plaza_monitor as pm


class MockPlazaServer:
    """Thread-safe local HTTP server simulating Plaza Resident Services DOM & auth flows."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _cookie_dict(self):
                raw = self.headers.get("Cookie", "")
                c = http.cookies.SimpleCookie()
                c.load(raw)
                return {k: v.value for k, v in c.items()}

            def _is_authed(self):
                with outer.lock:
                    token = self._cookie_dict().get("plaza_session")
                    return bool(token and token in outer.valid_sessions)

            def _send_html(self, status, html, extra_headers=None):
                body = html.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status, obj, extra_headers=None):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _nav_html(self, authed):
                if authed:
                    return """
                    <zds-navigation>
                      <zds-navigation-link slot="navigation-link" aria-label="My Plaza" class="hydrated">
                        <div class="zds-navigation-link" tabindex="0"><span>My Plaza</span></div>
                      </zds-navigation-link>
                      <zds-navigation-link slot="navigation-link" aria-label="Log out" class="hydrated">
                        <a href="/logout">Log out</a>
                      </zds-navigation-link>
                    </zds-navigation>
                    """
                return f"""
                <zds-navigation>
                  <zds-navigation-link slot="navigation-link" aria-label="Login" class="hydrated"
                      style="display:inline-block;cursor:pointer;" onclick="openLoginDrawer()">
                    <div class="zds-navigation-link" tabindex="0">
                      <span class="zds-hidden md:zds-block" aria-hidden="true">Login</span>
                    </div>
                  </zds-navigation-link>
                  <div id="drawer-host"></div>
                </zds-navigation>
                <script>
                  function openLoginDrawer() {{
                    setTimeout(() => {{
                      document.getElementById('drawer-host').innerHTML = `
                        <div id="login-drawer">
                          <h2>LOGIN TO PLAZA RESIDENT SERVICES</h2>
                          <form class="zds-flex-col zds-gap-8" onsubmit="submitPlazaLogin(event)">
                            <div data-zds-name="ZdsInputText" data-testid="input-text">
                              <input tabindex="0" type="text" name="username" />
                            </div>
                            <div data-zds-name="ZdsInputPassword" data-testid="input-text">
                              <input autocomplete="off" tabindex="0" type="password" name="password" />
                            </div>
                            <div data-zds-name="ZdsButton">
                              <button type="submit">Login</button>
                            </div>
                            <div id="login-err" style="color:red;"></div>
                          </form>
                        </div>
                      `;
                    }}, {outer.login_drawer_delay_ms});
                  }}
                  function submitPlazaLogin(e) {{
                    e.preventDefault();
                    const form = e.target;
                    const u = form.querySelector('input[name="username"]').value;
                    const p = form.querySelector('input[name="password"]').value;
                    fetch('/api/login', {{
                      method: 'POST',
                      headers: {{'Content-Type': 'application/json'}},
                      body: JSON.stringify({{username: u, password: p}})
                    }}).then(r => r.json()).then(data => {{
                      if (data.ok) {{
                        setTimeout(() => {{
                          document.querySelector('zds-navigation').innerHTML =
                            '<zds-navigation-link slot="navigation-link" aria-label="My Plaza"><div tabindex="0"><span>My Plaza</span></div></zds-navigation-link>' +
                            '<a href="/logout">Log out</a>';
                        }}, {outer.auth_settle_delay_ms});
                      }} else {{
                        document.getElementById('login-err').innerText = 'Invalid username or password';
                      }}
                    }});
                  }}
                </script>
                """

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                with outer.lock:
                    outer.requests.append((self.command, self.path, self.headers.get("Host", "")))
                    status_override = outer.path_status_queue.get(path)
                    if status_override:
                        code = status_override.pop(0)
                        if not status_override:
                            del outer.path_status_queue[path]
                        self._send_html(code, f"<h1>{code} Bad Gateway</h1>")
                        return

                if path in ("/", "/en", "/en/"):
                    authed = self._is_authed()
                    cookie_banner = ""
                    if outer.show_cookie_banner:
                        cookie_banner = """
                        <div id="CybotCookiebotDialog" role="region" class="CybotEdge CybotCookiebotDialogActive"
                             style="position:fixed;inset:0;background:rgba(0,0,0,0.6);z-index:9999;">
                          <h2>This website uses cookies</h2>
                          <button id="CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll"
                                  onclick="document.getElementById('CybotCookiebotDialog').remove()">Allow all</button>
                          <button id="CybotCookiebotDialogBodyLevelButtonCustomize">Customize</button>
                        </div>
                        """
                    search_trap = ""
                    if outer.show_search_input_on_home:
                        search_trap = '<input id="city-search" type="text" placeholder="Search city">'
                    html = f"""<!doctype html>
                    <html><body>
                    {cookie_banner}
                    <header>{self._nav_html(authed)}</header>
                    {search_trap}
                    <main><h1>Plaza Resident Services</h1></main>
                    </body></html>"""
                    self._send_html(200, html)
                    return

                if path == "/en/availables-places/living-place":
                    authed = self._is_authed()
                    with outer.lock:
                        listings = list(outer.listings)
                        empty_text = outer.empty_text
                        strip_filters = outer.strip_filters_on_list
                        rewrite_sort = outer.rewrite_zoekprofiel_to_price

                    cards_js = []
                    for item in listings:
                        slug = item["slug"]
                        title = item["title"]
                        new_tab_attr = ' target="_blank"' if item.get("new_tab") else ""
                        if item.get("duplicate_short_link"):
                            cards_js.append(
                                f'<div class="card"><a href="/en/availables-places/living-place/details/{slug}/"{new_tab_attr}></a>'
                                f'<a href="/en/availables-places/living-place/details/{slug}"{new_tab_attr}>{title}</a></div>'
                            )
                        elif item.get("longer_first_duplicate"):
                            cards_js.append(
                                f'<div class="card"><a href="/en/availables-places/living-place/details/{slug}"{new_tab_attr}>{title}</a>'
                                f'<a href="/en/availables-places/living-place/details/{slug}/"{new_tab_attr}>Go</a></div>'
                            )
                        else:
                            cards_js.append(
                                f'<div class="card"><a href="/en/availables-places/living-place/details/{slug}"{new_tab_attr}>{title}</a></div>'
                            )
                    cards_html = "".join(cards_js)
                    empty_html = f'<div class="empty">{empty_text}</div>' if not listings else ""
                    strip_js = (
                        "history.replaceState(null, '', '/en/availables-places/living-place');"
                        if strip_filters
                        else ""
                    )
                    rewrite_js = (
                        """
                        if ((window.location.hash || '').includes('gesorteerd-op=zoekprofiel')) {
                          history.replaceState(
                            null, '',
                            window.location.pathname + window.location.hash.replace('gesorteerd-op=zoekprofiel', 'gesorteerd-op=prijs%2B')
                          );
                        }
                        """
                        if rewrite_sort and not strip_filters
                        else ""
                    )
                    cookie_banner = ""
                    if outer.show_cookie_banner_on_list:
                        cookie_banner = """
                        <div id="CybotCookiebotDialog" role="region" class="CybotEdge CybotCookiebotDialogActive"
                             style="position:fixed;inset:0;background:rgba(0,0,0,0.6);z-index:9999;">
                          <button id="CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll"
                                  onclick="document.getElementById('CybotCookiebotDialog').remove()">Allow all</button>
                        </div>
                        """
                    html = f"""<!doctype html>
                    <html><body>
                    {cookie_banner}
                    <header>{self._nav_html(authed)}</header>
                    <div id="object-frontend-resultlist">
                      <div objecten-list-aanbod-api="" id="app"></div>
                    </div>
                    <script>
                      {strip_js}
                      {rewrite_js}
                      const hash = window.location.hash || '';
                      const hasLoc = hash.includes('locatie=');
                      const app = document.getElementById('app');
                      if (!hasLoc) {{
                        app.innerHTML = '<div class="empty">Missing filters</div>';
                      }} else {{
                        app.innerHTML = `<div class="woningaanbod-lijst">{cards_html or empty_html}</div>`;
                      }}
                    </script>
                    </body></html>"""
                    self._send_html(200, html)
                    return

                if path.startswith("/en/availables-places/living-place/details/"):
                    slug = path.rsplit("/", 1)[-1]
                    with outer.lock:
                        item = next((x for x in outer.listings if x["slug"] == slug), None)
                        outer.opened_slugs.append(slug)
                    authed = self._is_authed()
                    if not item:
                        self._send_html(404, "<h1>Not found</h1>")
                        return
                    state = item.get("state", "can_reply")
                    slug_js = json.dumps(slug)

                    # Simulate Plaza rendering the Reply form even when logged out!
                    if not authed and state not in ("force_missing_while_logged_in",):
                        html = f"""<!doctype html>
                        <html><body>
                        <header>{self._nav_html(False)}</header>
                        <h1>{item["title"]}</h1>
                        <nav><a class="active" href="#object-details-reageren">Reply</a></nav>
                        <section id="object-details-reageren">
                          <h2>Reply</h2>
                          <div reageer-form="">
                            <form name="reactForm" onsubmit="return loggedOutReply(event)">
                              <input type="submit" class="reageer-button ng-scope" value="Reply">
                            </form>
                          </div>
                        </section>
                        <script>
                          function loggedOutReply(e) {{
                            e.preventDefault();
                            fetch('/api/logged_out_reply_attempt', {{
                              method: 'POST',
                              headers: {{'Content-Type': 'application/json'}},
                              body: JSON.stringify({{slug: {slug_js}}})
                            }});
                            openLoginDrawer();
                            return false;
                          }}
                        </script>
                        </body></html>"""
                        self._send_html(200, html)
                        return

                    subnav_html = (
                        '<nav><a class="active" href="#object-details-reageren" onclick="recordAnchorJump()">Reply</a></nav>'
                        '<script>function recordAnchorJump() {'
                        '  fetch("/api/jump", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({slug: ' + slug_js + '})});'
                        '}</script>'
                    )

                    delete_script = (
                        '<script>function doDeleteComment(e){'
                        'e.preventDefault();'
                        f'fetch("/api/delete_comment", {{method:"POST", headers:{{"Content-Type":"application/json"}}, body: JSON.stringify({{slug: {slug_js}}})}});'
                        'return false;'
                        '}</script>'
                    )
                    if state == "already_replied_delete_response":
                        controls = '<section id="object-details-reageren"><h2>Reply</h2><button>Delete response</button></section>'
                    elif state == "already_replied_cancel_reply":
                        controls = '<section id="object-details-reageren"><h2>Reply</h2><button>Cancel reply</button></section>'
                    elif state == "already_replied_verwijder_reactie":
                        controls = '<section id="object-details-reageren"><h2>Reply</h2><button>Verwijder reactie</button></section>'
                    elif state == "already_replied_delete_comment":
                        controls = (
                            '<section id="object-details-reageren"><h2>Reply</h2><div reageer-form="">'
                            '<form name="reactForm" onsubmit="return doDeleteComment(event)">'
                            '<input type="submit" class="reageer-button ng-scope" value="Delete comment">'
                            '</form></div></section>'
                            + delete_script
                        )
                    elif state == "already_replied_unknown_delete_wording":
                        controls = (
                            '<section id="object-details-reageren"><h2>Reply</h2><div reageer-form="">'
                            '<form name="reactForm" onsubmit="return doDeleteComment(event)">'
                            '<input type="submit" class="reageer-button ng-scope" value="Delete my entry">'
                            '</form></div></section>'
                            + delete_script
                        )
                    elif state == "already_replied_text_only":
                        controls = (
                            '<section id="object-details-reageren"><h2>Reply</h2>'
                            '<p>You have already replied to this living place.</p></section>'
                        )
                    elif state == "already_pending_duplicate_banner":
                        controls = (
                            f"{subnav_html}"
                            '<section id="object-details-reageren"><h2>Reply</h2>'
                            '<div class="warning-message ng-scope"><span class="icon-br_uitroepteken"></span>'
                            '<span class="message ng-scope" ng-translate="error_winkel-reactie-dubbel">'
                            'Responding is not possible because you cannot respond to the same property twice'
                            '</span></div></section>'
                        )
                    elif state == "blocked_max_responses_warning":
                        controls = (
                            f"{subnav_html}"
                            '<section id="object-details-reageren"><h2>Reply</h2>'
                            '<div class="warning-message ng-scope"><span class="icon-br_uitroepteken"></span>'
                            '<span class="message ng-scope" ng-translate="error_winkel-reactie-max">'
                            'Responding is not possible because you have reached the maximum number of responses'
                            '</span></div></section>'
                        )
                    elif state == "reply_then_pending_duplicate_banner":
                        controls = f"""
                        {subnav_html}
                        <section id="object-details-reageren">
                          <h2>Reply</h2>
                          <div id="react-host" reageer-form="">
                            <form name="reactForm" onsubmit="return doReplyPendingDup(event)">
                              <input type="submit" class="reageer-button ng-scope" value="Reply">
                            </form>
                          </div>
                        </section>
                        <script>
                          function doReplyPendingDup(e) {{
                            e.preventDefault();
                            fetch('/api/respond', {{
                              method: 'POST',
                              headers: {{'Content-Type': 'application/json'}},
                              body: JSON.stringify({{slug: {slug_js}}})
                            }}).then(() => {{
                              document.getElementById('react-host').outerHTML =
                                '<div class="warning-message ng-scope">' +
                                '<span class="icon-br_uitroepteken"></span>' +
                                '<span class="message ng-scope" ng-translate="error_winkel-reactie-dubbel">' +
                                'Responding is not possible because you cannot respond to the same property twice' +
                                '</span></div>';
                            }});
                            return false;
                          }}
                        </script>
                        """
                    elif state in ("missing_button", "force_missing_while_logged_in"):
                        controls = '<section id="object-details-reageren"><h2>Reply</h2><p>Closed for replies.</p></section>'
                    elif state == "disabled":
                        controls = (
                            '<section id="object-details-reageren"><h2>Reply</h2>'
                            '<div reageer-form=""><form name="reactForm">'
                            '<input type="submit" disabled class="reageer-button ng-scope" value="Reply">'
                            '</form></div></section>'
                        )
                    elif state == "confirm_dialog":
                        controls = f"""
                        {subnav_html}
                        <section id="object-details-reageren">
                          <h2>Reply</h2>
                          <div reageer-form="">
                            <form name="reactForm" onsubmit="return openConfirm(event)">
                              <input type="submit" class="reageer-button ng-scope" value="Reply">
                            </form>
                          </div>
                        </section>
                        <div id="modal-host"></div>
                        <script>
                          function openConfirm(e) {{
                            e.preventDefault();
                            document.getElementById('modal-host').innerHTML =
                              '<div role="dialog" id="confirm-dialog">' +
                              '<p>Confirm your reply?</p>' +
                              '<button onclick="doConfirm()">Confirm</button>' +
                              '<button onclick="document.getElementById(\\'confirm-dialog\\').remove()">Close</button>' +
                              '</div>';
                            return false;
                          }}
                          function doConfirm() {{
                            fetch('/api/respond', {{
                              method: 'POST',
                              headers: {{'Content-Type': 'application/json'}},
                              body: JSON.stringify({{slug: {slug_js}}})
                            }}).then(() => {{
                              document.getElementById('modal-host').innerHTML = '';
                              document.querySelector('#object-details-reageren form').outerHTML = '<button>Cancel reply</button>';
                            }});
                          }}
                        </script>
                        """
                    elif state == "delayed_cancel_reply":
                        controls = f"""
                        {subnav_html}
                        <div id="late-host"></div>
                        <script>
                          setTimeout(() => {{
                            document.getElementById('late-host').innerHTML =
                              '<section id="object-details-reageren"><h2>Reply</h2>' +
                              '<button class="verwijder-reactie-button">Cancel reply</button></section>';
                          }}, 900);
                        </script>
                        """
                    elif state == "click_reply_triggers_logged_out":
                        controls = f"""
                        {subnav_html}
                        <section id="object-details-reageren">
                          <h2>Reply</h2>
                          <div reageer-form="">
                            <form name="reactForm" onsubmit="return forceRelogin(event)">
                              <input type="submit" class="reageer-button ng-scope" value="Reply">
                            </form>
                          </div>
                        </section>
                        <script>
                          function forceRelogin(e) {{
                            e.preventDefault();
                            document.querySelector('header').innerHTML =
                              '<zds-navigation><zds-navigation-link aria-label="Login"><span>Login</span></zds-navigation-link>' +
                              '<form><input type="password" name="password"></form></zds-navigation>';
                            return false;
                          }}
                        </script>
                        """
                    else:
                        controls = f"""
                        {subnav_html}
                        <div style="height:1200px">Details spacer</div>
                        <section id="object-details-reageren">
                          <h2>Reply</h2>
                          <div class="model-section"><h3>EersteKeusVoor</h3><strong>Quick responder</strong></div>
                          <div reageer-form="">
                            <form name="reactForm" onsubmit="return doReply(event)">
                              <input type="submit" class="reageer-button ng-scope" value="Reply">
                            </form>
                          </div>
                        </section>
                        <div id="popup-host"></div>
                        <script>
                          function doReply(e) {{
                            e.preventDefault();
                            fetch('/api/respond', {{
                              method: 'POST',
                              headers: {{'Content-Type': 'application/json'}},
                              body: JSON.stringify({{slug: {slug_js}}})
                            }}).then(() => {{
                              document.querySelector('#object-details-reageren form').outerHTML =
                                '<form name="reactForm" onsubmit="return doDeleteComment(event)">' +
                                '<input type="submit" class="reageer-button ng-scope" value="Delete comment"></form>';
                              document.getElementById('popup-host').innerHTML =
                                '<div role="dialog" id="reminder-dialog">Reminder <button onclick="deleteResp()">Delete response</button></div>';
                              window.addEventListener('keydown', (ev) => {{
                                if (ev.key === 'Escape') {{
                                  const d = document.getElementById('reminder-dialog');
                                  if (d) d.remove();
                                }}
                              }});
                            }});
                            return false;
                          }}
                          function doDeleteComment(e) {{
                            e.preventDefault();
                            fetch('/api/delete_comment', {{
                              method: 'POST',
                              headers: {{'Content-Type': 'application/json'}},
                              body: JSON.stringify({{slug: {slug_js}}})
                            }});
                            return false;
                          }}
                          function deleteResp() {{
                            document.getElementById('popup-host').innerHTML = '<button>Reply</button>';
                          }}
                        </script>
                        """
                    self._send_html(
                        200,
                        f'<!doctype html><html><body><header>{self._nav_html(True)}</header><h1>{item["title"]}</h1>{controls}</body></html>',
                    )
                    return

                self._send_html(404, "<h1>Not found</h1>")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length).decode("utf-8") if length else "{}"
                if self.path == "/api/login":
                    payload = json.loads(raw or "{}")
                    if (
                        payload.get("username") == outer.expected_username
                        and payload.get("password") == outer.expected_password
                    ):
                        with outer.lock:
                            outer.login_attempts.append((payload.get("username"), True))
                            outer.session_seq += 1
                            tok = f"plaza_sess_{outer.session_seq}"
                            outer.valid_sessions.add(tok)
                        self._send_json(200, {"ok": True}, {"Set-Cookie": f"plaza_session={tok}; Path=/"})
                    else:
                        with outer.lock:
                            outer.login_attempts.append((payload.get("username"), False))
                        self._send_json(401, {"ok": False})
                    return
                if self.path == "/api/respond":
                    with outer.lock:
                        outer.respond_posts.append(raw)
                    self._send_json(200, {"ok": True})
                    return
                if self.path == "/api/delete_comment":
                    with outer.lock:
                        outer.delete_comment_clicks.append(raw)
                    self._send_json(200, {"ok": True})
                    return
                if self.path == "/api/jump":
                    with outer.lock:
                        outer.jump_clicks.append(raw)
                    self._send_json(200, {"ok": True})
                    return
                if self.path == "/api/logged_out_reply_attempt":
                    with outer.lock:
                        outer.logged_out_reply_clicks.append(raw)
                    self._send_json(401, {"ok": False})
                    return
                self._send_json(404, {"ok": False})

        class ThreadingTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        self.httpd = ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def reset(self):
        with self.lock:
            self.requests = []
            self.opened_slugs = []
            self.respond_posts = []
            self.delete_comment_clicks = []
            self.jump_clicks = []
            self.logged_out_reply_clicks = []
            self.login_attempts = []
            self.valid_sessions = set()
            self.session_seq = 0
            self.path_status_queue = {}
            self.listings = []
            self.expected_username = "plaza_user"
            self.expected_password = "super-secret-pw"
            self.show_cookie_banner = False
            self.show_cookie_banner_on_list = False
            self.show_search_input_on_home = False
            self.login_drawer_delay_ms = 50
            self.auth_settle_delay_ms = 50
            self.strip_filters_on_list = False
            self.rewrite_zoekprofiel_to_price = True
            self.empty_text = "0 advertisements"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class PlazaMonitorIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = MockPlazaServer()

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def setUp(self):
        self.server.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        base_url = f"http://127.0.0.1:{self.server.port}"
        list_url = (
            f"{base_url}/en/availables-places/living-place#?gesorteerd-op=zoekprofiel"
            "&locatie=Delft-Nederland%2B-%2BZuid-Holland"
        )
        self.patches = [
            mock.patch.object(pm, "START_URL", f"{base_url}/en/"),
            mock.patch.object(pm, "BASE_LIST_URL", f"{base_url}/en/availables-places/living-place"),
            mock.patch.object(pm, "LIST_URL", list_url),
            mock.patch.object(pm, "LOCATIONS", ["Delft-Nederland%2B-%2BZuid-Holland"]),
            mock.patch.object(pm, "DB_PATH", self.tmp_path / "test_seen.sqlite3"),
            mock.patch.object(pm, "DEBUG_DIR", self.tmp_path / "debug"),
            mock.patch.object(pm, "USERNAME", "plaza_user"),
            mock.patch.object(pm, "PASSWORD", "super-secret-pw"),
            mock.patch.object(pm, "AUTO_RESPOND", True),
            mock.patch.object(pm, "HEADLESS", True),
            mock.patch.object(pm, "LOOP_MINUTES", 0.0),
            mock.patch.object(pm, "POLL_SECONDS", 1),
            mock.patch.object(pm, "POLL_JITTER_SECONDS", 0.0),
            mock.patch.object(pm, "SCAN_MARGIN_SECONDS", 0.0),
            mock.patch.object(pm, "MAX_CONSECUTIVE_FAILURES", 5),
            mock.patch.object(pm, "USE_SESSION", False),
            mock.patch.object(pm, "TELEGRAM_BOT_TOKEN", ""),
            mock.patch.object(pm, "TELEGRAM_CHAT_ID", ""),
            mock.patch.object(pm, "_notified_this_process", set()),
        ]
        for p in self.patches:
            p.start()
        pm.init_db()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def test_cookiebot_single_step_zds_login_sort_rewrite_and_reply(self):
        self.server.show_cookie_banner = True
        self.server.show_cookie_banner_on_list = True
        self.server.show_search_input_on_home = True
        self.server.login_drawer_delay_ms = 200
        self.server.auth_settle_delay_ms = 350
        self.server.listings = [
            {
                "slug": "17852-jandeoudeweg-506-delft",
                "title": "Jan de Oudeweg 506 €946",
                "duplicate_short_link": True,
                "state": "can_reply",
            },
            {
                "slug": "17853-jandeoudeweg-94-delft",
                "title": "Jan de Oudeweg 94 €1029",
                "longer_first_duplicate": True,
                "state": "already_replied_delete_response",
            },
        ]

        events = []

        async def rec_notify(msg):
            if "New matching listing" in msg:
                await asyncio.sleep(0.4)
                events.append(("notified_new", len(self.server.respond_posts)))
            elif "Responded:" in msg:
                events.append(("notified_responded", len(self.server.respond_posts)))
            return True

        with mock.patch.object(pm, "notify", side_effect=rec_notify):
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ok = await pm.run(browser)
                finally:
                    await browser.close()

        self.assertTrue(ok)
        self.assertEqual(self.server.login_attempts, [("plaza_user", True)])
        self.assertEqual(len(self.server.respond_posts), 1)
        self.assertIn("17852-jandeoudeweg-506-delft", self.server.respond_posts[0])
        # Sub-nav anchor href="#object-details-reageren" must NOT be clicked!
        self.assertEqual(self.server.jump_clicks, [])
        # POST /api/respond completed BEFORE notify_new ran.
        self.assertEqual(events, [("notified_new", 1), ("notified_responded", 1)])

        url1 = f"http://127.0.0.1:{self.server.port}/en/availables-places/living-place/details/17852-jandeoudeweg-506-delft"
        url2 = f"http://127.0.0.1:{self.server.port}/en/availables-places/living-place/details/17853-jandeoudeweg-94-delft"
        key1 = pm.hashlib.sha256(url1.encode()).hexdigest()
        key2 = pm.hashlib.sha256(url2.encode()).hexdigest()
        self.assertEqual(pm.get_offer(key1)["status"], "responded")
        self.assertEqual(pm.get_offer(key1)["notified"], 1)
        self.assertEqual(pm.get_offer(key2)["status"], "already_responded")
        self.assertTrue(pm.has_done_slug("17852-jandeoudeweg-506-delft"))

        # Second scan skips already-responded items.
        self.server.respond_posts.clear()
        with mock.patch.object(pm, "notify", side_effect=rec_notify):
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ok = await pm.run(browser)
                finally:
                    await browser.close()
        self.assertTrue(ok)
        self.assertEqual(self.server.respond_posts, [])
        self.assertEqual(self.server.delete_comment_clicks, [])

    async def test_invalid_credentials_raises_login_error(self):
        orig_wait = pm.wait_for_auth_settled

        async def _short_wait(page, timeout=15000):
            return await orig_wait(page, timeout=1200)

        with mock.patch.object(pm, "PASSWORD", "wrong-password"):
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ctx = await pm.create_context(browser)
                    page = await pm.create_page(ctx)
                    try:
                        with mock.patch.object(pm, "wait_for_auth_settled", side_effect=_short_wait):
                            with self.assertRaises(pm.LoginError):
                                await pm.login(page)
                    finally:
                        await pm._safe_close_context(ctx)
                finally:
                    await browser.close()
        self.assertEqual(self.server.login_attempts, [("plaza_user", False)])

    async def test_already_replied_variants_disabled_closed_and_confirm_dialog(self):
        self.server.listings = [
            {"slug": "2001-cancel-reply", "title": "Cancel Reply", "state": "already_replied_cancel_reply"},
            {"slug": "2002-verwijder", "title": "Verwijder Reactie", "state": "already_replied_verwijder_reactie"},
            {"slug": "2003-text-only", "title": "Text Already Replied", "state": "already_replied_text_only"},
            {"slug": "2004-delayed-cancel", "title": "Delayed Cancel", "state": "delayed_cancel_reply"},
            {"slug": "2005-disabled", "title": "Disabled", "state": "disabled"},
            {"slug": "2006-closed", "title": "Closed", "state": "force_missing_while_logged_in"},
            {"slug": "2007-confirm-dialog", "title": "Confirm Dialog", "state": "confirm_dialog"},
        ]

        with mock.patch.object(pm, "notify", new=mock.AsyncMock(return_value=True)):
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ok = await pm.run(browser)
                finally:
                    await browser.close()

        self.assertTrue(ok)
        self.assertEqual(len(self.server.respond_posts), 1)
        self.assertIn("2007-confirm-dialog", self.server.respond_posts[0])

        base_detail = f"http://127.0.0.1:{self.server.port}/en/availables-places/living-place/details"
        for slug in ("2001-cancel-reply", "2002-verwijder", "2003-text-only", "2004-delayed-cancel"):
            key = pm.hashlib.sha256(f"{base_detail}/{slug}".encode()).hexdigest()
            self.assertEqual(pm.get_offer(key)["status"], "already_responded")
            self.assertEqual(pm.get_offer(key)["attempts"], 0)
        for slug in ("2005-disabled", "2006-closed"):
            key = pm.hashlib.sha256(f"{base_detail}/{slug}".encode()).hexdigest()
            self.assertEqual(pm.get_offer(key)["status"], "failed")
            self.assertEqual(pm.get_offer(key)["attempts"], 1)
        key_confirm = pm.hashlib.sha256(f"{base_detail}/2007-confirm-dialog".encode()).hexdigest()
        self.assertEqual(pm.get_offer(key_confirm)["status"], "responded")

        meta_texts = [p.read_text(encoding="utf-8") for p in pm.DEBUG_DIR.glob("*.meta.txt")]
        self.assertTrue(any("reason=respond_disabled" in txt and "2005-disabled" in txt for txt in meta_texts))
        self.assertTrue(any("reason=no_respond_button" in txt and "2006-closed" in txt for txt in meta_texts))

    async def test_unauthenticated_detail_page_still_showing_reply_triggers_relogin_without_clicking_reply(self):
        self.server.listings = [
            {"slug": "3001-logged-out-reply-trap", "title": "Auth Trap", "state": "can_reply"}
        ]
        orig_open = pm.open_from_list
        called = {"expired": False}

        async def expire_before_detail(page, item, list_url):
            if not called["expired"]:
                called["expired"] = True
                with self.server.lock:
                    self.server.valid_sessions.clear()
            return await orig_open(page, item, list_url)

        async with pm.async_playwright() as pw:
            browser = await pm.launch_browser(pw)
            try:
                with mock.patch.object(pm, "open_from_list", side_effect=expire_before_detail):
                    ok = await pm.run(browser)
            finally:
                await browser.close()

        self.assertTrue(ok)
        # Never clicked Reply while logged out!
        self.assertEqual(self.server.logged_out_reply_clicks, [])
        # Re-logged in cleanly and responded once!
        self.assertEqual(len(self.server.login_attempts), 2)
        self.assertEqual(len(self.server.respond_posts), 1)
        self.assertIn("3001-logged-out-reply-trap", self.server.respond_posts[0])
        url = f"http://127.0.0.1:{self.server.port}/en/availables-places/living-place/details/3001-logged-out-reply-trap"
        key = pm.hashlib.sha256(url.encode()).hexdigest()
        self.assertEqual(pm.get_offer(key)["status"], "responded")
        self.assertEqual(pm.get_offer(key)["attempts"], 0)

    async def test_empty_list_fast_scan_timing(self):
        self.server.listings = []
        started = pm.time.monotonic()
        async with pm.async_playwright() as pw:
            browser = await pm.launch_browser(pw)
            try:
                ok = await pm.run(browser)
            finally:
                await browser.close()
        elapsed = pm.time.monotonic() - started
        self.assertTrue(ok)
        self.assertLess(elapsed, 12.0)

    async def test_loop_http_502_recovery_without_extra_login(self):
        self.server.listings = []
        async with pm.async_playwright() as pw:
            browser = await pm.launch_browser(pw)
            try:
                with (
                    mock.patch.object(pm, "LOOP_MINUTES", 0.28),
                    mock.patch.object(pm, "POLL_SECONDS", 0.2),
                    mock.patch.object(pm, "SCAN_MARGIN_SECONDS", 0.1),
                ):
                    orig_scan = pm.scan_once
                    calls = {"n": 0}

                    async def wrapped_scan(page, context, **kwargs):
                        calls["n"] += 1
                        if calls["n"] == 2:
                            with self.server.lock:
                                self.server.path_status_queue["/en/availables-places/living-place"] = [502]
                        return await orig_scan(page, context, **kwargs)

                    with mock.patch.object(pm, "scan_once", side_effect=wrapped_scan):
                        ok = await pm.run(browser)
            finally:
                await browser.close()

        self.assertTrue(ok)
        self.assertGreaterEqual(calls["n"], 3)
        self.assertEqual(len(self.server.login_attempts), 1)

    async def test_session_expiry_mid_loop_triggers_clean_relogin(self):
        self.server.listings = []
        orig_scan = pm.scan_once
        calls = {"n": 0}

        async def expire_and_add(page, context, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2 and not kwargs.get("fresh_login"):
                with self.server.lock:
                    self.server.valid_sessions.clear()
                    self.server.listings = [
                        {"slug": "4001-after-relogin", "title": "After Relogin", "state": "can_reply"}
                    ]
            return await orig_scan(page, context, **kwargs)

        async with pm.async_playwright() as pw:
            browser = await pm.launch_browser(pw)
            try:
                with (
                    mock.patch.object(pm, "LOOP_MINUTES", 0.25),
                    mock.patch.object(pm, "POLL_SECONDS", 0.2),
                    mock.patch.object(pm, "SCAN_MARGIN_SECONDS", 0.1),
                    mock.patch.object(pm, "scan_once", side_effect=expire_and_add),
                ):
                    ok = await pm.run(browser)
            finally:
                await browser.close()

        self.assertTrue(ok)
        self.assertEqual(len(self.server.login_attempts), 2)
        self.assertEqual(len(self.server.respond_posts), 1)
        self.assertIn("4001-after-relogin", self.server.respond_posts[0])

    async def test_filter_loss_guard_refuses_unfiltered_scan(self):
        self.server.strip_filters_on_list = True
        async with pm.async_playwright() as pw:
            browser = await pm.launch_browser(pw)
            try:
                with mock.patch.object(pm, "alert_once", new=mock.AsyncMock()):
                    with self.assertRaises(RuntimeError) as ctx:
                        await pm.run(browser)
            finally:
                await browser.close()
        self.assertIn("Filters not active", str(ctx.exception))

    async def test_telegram_redaction_and_alert_once_cooldown(self):
        token = "123456:SECRET_TOKEN_ABC"
        with (
            mock.patch.object(pm, "TELEGRAM_BOT_TOKEN", token),
            mock.patch.object(pm, "TELEGRAM_CHAT_ID", "99999"),
            mock.patch.object(
                pm,
                "_send_telegram_sync",
                side_effect=urllib.error.URLError(f"failed calling https://api.telegram.org/bot{token}/sendMessage"),
            ),
            self.assertLogs(pm.log, level=logging.WARNING) as cm,
        ):
            await pm.alert_once("Something broke")

        joined = "\n".join(cm.output)
        self.assertNotIn(token, joined)
        self.assertIn("***", joined)
        self.assertIsNone(pm.get_meta("last_alert"))

        with (
            mock.patch.object(pm, "TELEGRAM_BOT_TOKEN", token),
            mock.patch.object(pm, "TELEGRAM_CHAT_ID", "99999"),
            mock.patch.object(pm, "_send_telegram_sync", return_value=None) as send_mock,
        ):
            await pm.alert_once("Something broke again")
            await pm.alert_once("Suppressed during cooldown")
            self.assertEqual(send_mock.call_count, 1)
        self.assertIsNotNone(pm.get_meta("last_alert"))

    async def test_poll_interval_jitter_bounds_and_zero_jitter(self):
        with (
            mock.patch.object(pm, "POLL_SECONDS", 16),
            mock.patch.object(pm, "POLL_JITTER_SECONDS", 0.0),
        ):
            self.assertEqual(pm._next_poll_interval(), 16.0)

        with (
            mock.patch.object(pm, "POLL_SECONDS", 16),
            mock.patch.object(pm, "POLL_JITTER_SECONDS", 1.0),
        ):
            with mock.patch.object(pm.random, "uniform", return_value=-1.0) as uni_mock:
                self.assertEqual(pm._next_poll_interval(), 15.0)
                uni_mock.assert_called_once_with(-1.0, 1.0)

            with mock.patch.object(pm.random, "uniform", return_value=1.0):
                self.assertEqual(pm._next_poll_interval(), 17.0)

            samples = [pm._next_poll_interval() for _ in range(100)]
            self.assertTrue(all(15.0 <= val <= 17.0 for val in samples))
            self.assertGreater(len(set(samples)), 1)

    async def test_cli_login_only_mode_does_not_touch_db(self):
        db_file = self.tmp_path / "should_not_exist.sqlite3"
        with mock.patch.object(pm, "DB_PATH", db_file):
            rc = await pm.main(["--login-only"])
        self.assertEqual(rc, 0)
        self.assertFalse(db_file.exists())

    async def test_refresh_only_scan_is_fast_and_still_detects_cookiebot_and_logout(self):
        self.server.listings = []
        async with pm.async_playwright() as pw:
            browser = await pm.launch_browser(pw)
            try:
                ctx = await pm.create_context(browser)
                page = await pm.create_page(ctx)
                try:
                    res = await pm.scan_once(page, ctx, fresh_login=True, refresh_only=False)
                    self.assertEqual(res, "ok")

                    started = pm.time.monotonic()
                    res = await pm.scan_once(page, ctx, fresh_login=False, refresh_only=True)
                    elapsed = pm.time.monotonic() - started
                    self.assertEqual(res, "ok")
                    self.assertLess(elapsed, 2.0)

                    # Cookiebot appearing during a refresh-only scan is dismissed.
                    await page.add_init_script(
                        """
                        if (window.sessionStorage.getItem('injectCookiebot') === '1') {
                            window.sessionStorage.removeItem('injectCookiebot');
                            window.addEventListener('DOMContentLoaded', () => {
                                const div = document.createElement('div');
                                div.id = 'CybotCookiebotDialog';
                                div.setAttribute('role', 'region');
                                div.innerHTML = '<button id="CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll" onclick="this.parentElement.remove()">Allow all</button>';
                                document.body.appendChild(div);
                            });
                        }
                        """
                    )
                    await page.evaluate("window.sessionStorage.setItem('injectCookiebot', '1')")
                    res = await pm.scan_once(page, ctx, fresh_login=False, refresh_only=True)
                    self.assertEqual(res, "ok")
                    self.assertEqual(await page.locator("#CybotCookiebotDialog").count(), 0)

                    # Session expiry triggers relogin.
                    with self.server.lock:
                        self.server.valid_sessions.clear()
                    res = await pm.scan_once(page, ctx, fresh_login=False, refresh_only=True)
                    self.assertEqual(res, "relogin")

                    # Direct is_logged_out checks across ZDS & generic headers.
                    await page.set_content('<zds-navigation><zds-navigation-link aria-label="My Plaza"><div><span>My Plaza</span></div></zds-navigation-link></zds-navigation>')
                    self.assertFalse(await pm.is_logged_out(page, timeout=2500))

                    await page.set_content('<zds-navigation><zds-navigation-link aria-label="Login"><div><span>Login</span></div></zds-navigation-link></zds-navigation>')
                    self.assertTrue(await pm.is_logged_out(page, timeout=2500))

                    # Password field inside open login drawer also reports logged out.
                    await page.set_content('<zds-navigation><form><input type="password" name="password"><button type="submit">Login</button></form></zds-navigation>')
                    self.assertTrue(await pm.is_logged_out(page, timeout=500))

                    await page.set_content("<header><span>Loading...</span></header>")
                    self.assertFalse(await pm.is_logged_out(page, timeout=200))
                finally:
                    await pm._safe_close_context(ctx)
            finally:
                await browser.close()

    async def test_click_reply_opening_login_drawer_returns_logged_out(self):
        self.server.listings = [
            {"slug": "5001-reply-opens-login", "title": "Reply Opens Login", "state": "click_reply_triggers_logged_out"}
        ]
        async with pm.async_playwright() as pw:
            browser = await pm.launch_browser(pw)
            try:
                ctx = await pm.create_context(browser)
                page = await pm.create_page(ctx)
                try:
                    await pm.login(page)
                    await pm.open_list(page, pm.LIST_URL)
                    items = await pm.collect_listings(page)
                    self.assertEqual(len(items), 1)
                    status, clicked = await pm.process_listing(page, items[0], None, pm.LIST_URL)
                    self.assertEqual(status, "logged_out")
                    self.assertFalse(clicked)
                finally:
                    await pm._safe_close_context(ctx)
            finally:
                await browser.close()

    async def test_delete_comment_reageer_button_is_never_clicked_and_marks_already_responded(self):
        self.server.listings = [
            {
                "slug": "6001-delete-comment",
                "title": "Delete Comment Listing",
                "state": "already_replied_delete_comment",
            },
            {
                "slug": "6002-unknown-delete",
                "title": "Unknown Delete Wording",
                "state": "already_replied_unknown_delete_wording",
            },
        ]

        with mock.patch.object(pm, "notify", new=mock.AsyncMock(return_value=True)) as notify_mock:
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ok = await pm.run(browser)
                finally:
                    await browser.close()

        self.assertTrue(ok)
        self.assertEqual(self.server.delete_comment_clicks, [])
        self.assertEqual(self.server.respond_posts, [])
        notify_mock.assert_not_called()

        base_detail = f"http://127.0.0.1:{self.server.port}/en/availables-places/living-place/details"
        for slug in ("6001-delete-comment", "6002-unknown-delete"):
            key = pm.hashlib.sha256(f"{base_detail}/{slug}".encode()).hexdigest()
            self.assertEqual(pm.get_offer(key)["status"], "already_responded")
            self.assertEqual(pm.get_offer(key)["attempts"], 0)

    async def test_reply_confirmed_by_pending_duplicate_banner_and_preexisting_duplicate_skipped(self):
        self.server.listings = [
            {
                "slug": "7001-reply-pending-dup",
                "title": "Reply Then Pending Dup",
                "state": "reply_then_pending_duplicate_banner",
            },
            {
                "slug": "7002-preexisting-pending-dup",
                "title": "Already Pending Dup",
                "state": "already_pending_duplicate_banner",
            },
        ]
        messages = []

        async def rec_notify(msg):
            messages.append(msg)
            return True

        with mock.patch.object(pm, "notify", side_effect=rec_notify):
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ok = await pm.run(browser)
                finally:
                    await browser.close()

        self.assertTrue(ok)
        self.assertEqual(len(self.server.respond_posts), 1)
        self.assertIn("7001-reply-pending-dup", self.server.respond_posts[0])
        self.assertEqual(self.server.jump_clicks, [])
        self.assertEqual(self.server.delete_comment_clicks, [])
        self.assertEqual(len(messages), 2)
        self.assertIn("New matching listing", messages[0])
        self.assertIn("✅ Responded:", messages[1])
        self.assertEqual(list(pm.DEBUG_DIR.glob("*")) if pm.DEBUG_DIR.exists() else [], [])

        base_detail = f"http://127.0.0.1:{self.server.port}/en/availables-places/living-place/details"
        key1 = pm.hashlib.sha256(f"{base_detail}/7001-reply-pending-dup".encode()).hexdigest()
        key2 = pm.hashlib.sha256(f"{base_detail}/7002-preexisting-pending-dup".encode()).hexdigest()
        self.assertEqual(pm.get_offer(key1)["status"], "responded")
        self.assertEqual(pm.get_offer(key2)["status"], "already_responded")

    async def test_cannot_respond_warning_notifies_once_for_manual_action_without_error(self):
        self.server.listings = [
            {
                "slug": "8001-max-responses-warning",
                "title": "Max Responses Warning €1029",
                "state": "blocked_max_responses_warning",
            }
        ]
        messages = []

        async def rec_notify(msg):
            messages.append(msg)
            return True

        with mock.patch.object(pm, "notify", side_effect=rec_notify):
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ok = await pm.run(browser)
                finally:
                    await browser.close()

        self.assertTrue(ok)
        self.assertEqual(self.server.respond_posts, [])
        self.assertEqual(self.server.jump_clicks, [])
        self.assertEqual(len(messages), 1)
        self.assertIn("manual action needed", messages[0])
        self.assertIn("Max Responses Warning €1029", messages[0])
        self.assertIn("8001-max-responses-warning", messages[0])
        self.assertIn("maximum number of responses", messages[0])
        self.assertNotIn("No Reply button found", messages[0])
        self.assertEqual(list(pm.DEBUG_DIR.glob("*")) if pm.DEBUG_DIR.exists() else [], [])

        url = f"http://127.0.0.1:{self.server.port}/en/availables-places/living-place/details/8001-max-responses-warning"
        key = pm.hashlib.sha256(url.encode()).hexdigest()
        row = pm.get_offer(key)
        self.assertEqual(row["status"], "blocked_cannot_respond")
        self.assertEqual(row["notified"], 1)
        self.assertEqual(row["attempts"], 0)

        # Second scan skips it with 0 notifications.
        messages.clear()
        with mock.patch.object(pm, "notify", side_effect=rec_notify):
            async with pm.async_playwright() as pw:
                browser = await pm.launch_browser(pw)
                try:
                    ok = await pm.run(browser)
                finally:
                    await browser.close()
        self.assertTrue(ok)
        self.assertEqual(messages, [])


if __name__ == "__main__":
    unittest.main()
