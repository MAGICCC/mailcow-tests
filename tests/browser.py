"""A real Chromium for the tests of the web interface. It runs on the client VM without a screen."""
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as expected
from selenium.webdriver.support.ui import WebDriverWait

from helpers import step

HOST = "mail.cow.test"

# In the page: waits until nothing is loading any more. A script error can keep jQuery's counter up forever, so it ends the
# waiting too. The error itself is in the browser's log, see Browser.errors()
IDLE = """
if (!window.e2eErrors) { window.e2eErrors = []; addEventListener('error', e => e2eErrors.push(e.message)); }
const pause = ms => new Promise(r => setTimeout(r, ms));
const idle = async () => {
  // tables start to load when they become visible, the browser notices that with the next frame
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  for (let i = 0, calm = 0; i < 600; i++, await pause(20)) {
    calm = document.readyState === 'complete' && (!window.jQuery || !jQuery.active || e2eErrors.length) ? calm + 1 : 0;
    if (calm > 1) return true;
  }
  return false;
};
"""

# Opens every tab of the page and notes what is wrong. The argument says whether only the width is of interest
LOOK = IDLE + r"""
const [onlyWidth, done] = arguments, page = document.documentElement;
const tabs = [...document.querySelectorAll('[data-bs-toggle=tab]')];
const extra = () => page.scrollWidth - page.clientWidth;
(async () => {
  const look = {tabs: tabs.length, loaded: true, leftovers: [], wide: [], language: page.lang,
                direction: getComputedStyle(document.body).direction};
  for (const tab of tabs.length ? tabs : [null]) {
    if (tab) tab.click();
    // the menu that the tab is in, a real click would close it
    document.querySelectorAll('.dropdown-menu.show').forEach(menu => menu.classList.remove('show'));
    if (!onlyWidth && !await idle()) look.loaded = false;
    // charts and tables need a moment to adapt to another width
    for (let i = 0; i < 20 && extra() > 1; i++) await pause(50);
    if (extra() > 1) look.wide.push((tab ? tab.dataset.bsTarget + ' ' : '') + extra() + ' px');
  }
  // placeholders, twig or JavaScript that ended up in a text, also in closed menus and dialogs
  const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) {
    const text = texts.currentNode.textContent.trim();
    if (/%(\d+\$)?[sd]\b|\{\{|\bundefined\b|\[object |\bNaN\b|&(lt|gt|amp|quot);/.test(text)
        && !texts.currentNode.parentElement.closest('script, style, code, pre, textarea')) look.leftovers.push(text.slice(0, 120));
  }
  look.leftovers = [...new Set(look.leftovers)];
  const all = [...document.querySelectorAll('*')];
  // names that scripts make up, some only when a table has been in view long enough
  const generated = /DataTables|dt-|bs-select|tooltip|popover|\d{4,}|table_(wrapper|filter|info|length|paginate|next|previous|processing)$/i;
  look.elements = [...new Set(all.map(e => e.id || e.getAttribute('name')).filter(n => n && !generated.test(n)))];
  // a quotation mark in a text ends the attribute too early, the rest of the text becomes further attributes
  look.cut = all.filter(e => e.getAttributeNames().some(a => a.includes('"')))
    .map(e => e.dataset.bsOriginalTitle || e.title || e.placeholder || e.outerHTML).map(text => String(text).slice(-120));
  done(look);
})();
"""

# Opens every tab, unfolds every row of the tables, shows every tooltip, and notes which entries can be seen. An entry
# "was seen" if its script code, see script_code(), is in a text, in an attribute or in a field of the page
SHOW_ALL = IDLE + r"""
const done = arguments[0], tabs = [...document.querySelectorAll('[data-bs-toggle=tab]')], seen = new Set();
const note = text => { for (const m of String(text).matchAll(/xss\((?:`|&#0?96;)([\w-]+)/g)) seen.add(m[1]); };
const read = () => {
  for (const e of document.querySelectorAll('body, body *')) {
    for (const a of e.attributes) note(a.value);
    for (const n of e.childNodes) if (n.nodeType === 3) note(n.data);
    if ('value' in e) note(e.value);
  }
};
(async () => {
  for (const tab of tabs.length ? tabs : [null]) {
    if (tab) tab.click();
    document.querySelectorAll('.dropdown-menu.show').forEach(menu => menu.classList.remove('show'));
    await idle();
    if (window.jQuery && jQuery.fn.dataTable) for (const table of jQuery.fn.dataTable.tables({visible: true}))
      for (const cell of table.querySelectorAll('tbody tr:not(.parent):not(.child) > td:first-child')) cell.click();
    await idle();
    for (const e of document.querySelectorAll('[data-bs-toggle=tooltip]')) if (e.offsetParent) {
      bootstrap.Tooltip.getOrCreateInstance(e, {animation: false}).show();
    }
    await idle();
    read();
    for (const e of document.querySelectorAll('[data-bs-toggle=tooltip]')) bootstrap.Tooltip.getInstance(e)?.hide();
  }
  done([...seen]);
})();
"""
# in every new page: xss("name") notes that the script code of that entry has run
XSS = "window.e2eRan = []; window.xss = name => { window.e2eRan.push(String(name)); };"


def script_code(name):
    """A text that would run xss(name) if a page forgot to escape it: in HTML, in an attribute or inside a script"""
    assert " " not in name, "the code would end at the space"
    return f"'-xss(`{name}`)-'\"></script><img src=x onerror=xss(`{name}`)>"


@dataclass
class Account:
    """Somebody who can log in to the web interface"""
    name: str
    password: str
    login_page: str
    start: str  # the page after the login
    settings: str  # the page with the two-factor settings
    pages: list
    forbidden: list


class Browser:
    def __init__(self, ip):
        options = webdriver.ChromeOptions()
        for argument in ("--headless=new", f"--host-resolver-rules=MAP {HOST} {ip}", "--window-size=1366,900",
                         "--accept-lang=en-GB"):
            options.add_argument(argument)
        options.accept_insecure_certs = True
        options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
        self.driver = webdriver.Chrome(options, Service("/usr/bin/chromedriver"))
        self.driver.set_script_timeout(60)
        self.driver.set_page_load_timeout(60)
        self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": XSS})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.driver.quit()

    @property
    def path(self):
        return urlsplit(self.driver.current_url).path.rstrip("/") or "/"

    def open(self, path):
        """Returns the path the browser ends up at, for example the login page"""
        self.driver.get(f"https://{HOST}{path}")
        self.wait_until_loaded()
        return self.path

    @property
    def status(self):
        """HTTP status of the current page"""
        return self.driver.execute_script("return performance.getEntriesByType('navigation')[0].responseStatus")

    @property
    def language(self):
        return self.driver.execute_script("return document.documentElement.lang")

    def wait_until_loaded(self):
        self.driver.execute_async_script(IDLE + "idle().then(arguments[0]);")

    def shown(self, css, timeout=15):
        """Waits until the element can be seen. Some buttons exist twice, one of them is for small screens"""
        def visible(driver):
            return next((e for e in driver.find_elements(By.CSS_SELECTOR, css) if e.is_displayed()), None)
        return WebDriverWait(self.driver, timeout, 0.1, ignored_exceptions=[StaleElementReferenceException]).until(
            visible, f"{css} did not appear on {self.path}")

    def click(self, css):
        element = self.shown(css)
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", element)
        WebDriverWait(self.driver, 15, 0.1).until(expected.element_to_be_clickable(element)).click()

    def choose(self, name, value):
        """Picks an entry of mailcow's drop-down lists, which hide the real <select>"""
        self.click(f"button[data-id={name}]")
        number = self.driver.execute_script(
            f"return $('#{name} option').filter((i, o) => !$(o).is('.bs-title-option')).toArray()"
            f".findIndex(o => o.value === '{value}') + 1")
        self.click(f".bootstrap-select:has(#{name}) .dropdown-menu.show li:nth-child({number}) a")

    def fill(self, css, text):
        field = self.shown(css)
        # a dialog that is still opening takes the cursor away while typing
        for _ in range(10):
            field.clear()
            field.send_keys(text)
            if field.get_property("value") == text:
                return
            time.sleep(0.3)
        raise AssertionError(f"{css} does not keep what is typed")

    def tab(self, target):
        """Opens a tab, which may be an entry of a menu. For small screens there is a second button in the page"""
        self.driver.execute_script(
            "document.querySelector(`[data-bs-toggle=tab][data-bs-target='${arguments[0]}']`).click()", target)
        self.shown(target)
        self.wait_until_loaded()

    def find_row(self, table, text, button):
        """Searches a table for an entry, so that its button can be clicked. A narrow table hides them behind the first cell"""
        self.fill(f"#{table}_filter input", text)
        time.sleep(0.5)  # the search starts a moment after the last letter
        self.wait_until_loaded()
        if not self.driver.find_element(By.CSS_SELECTOR, button).is_displayed():
            self.driver.execute_script("arguments[0].closest('tr').cells[0].click()",
                                       self.driver.find_element(By.CSS_SELECTOR, button))
            button = f"tr.child {button}"
        return button

    def show_all(self):
        """Opens everything on the page. Returns the script codes that can be seen and those that have run"""
        seen = self.driver.execute_async_script(SHOW_ALL)
        return set(seen), set(self.driver.execute_script("return window.e2eRan"))

    def submit(self, css):
        """Clicks a button that loads a new page"""
        self.driver.execute_script("window.e2eOldPage = true")
        self.click(css)
        # while the pages change, the browser has no page to ask for a moment
        WebDriverWait(self.driver, 60, 0.1, ignored_exceptions=[WebDriverException]).until(
            lambda driver: driver.execute_script("return !window.e2eOldPage"), f"{css} did nothing")
        self.wait_until_loaded()

    def message(self):
        """The text of mailcow's message box, or an empty string"""
        boxes = self.driver.find_elements(By.CSS_SELECTOR, "[data-notify=container]")
        return " ".join(box.text.replace("×", "").strip() for box in boxes)

    def login(self, account, password=None):
        """Fills in the login page like a person"""
        self.open(account.login_page)
        self.fill("[name=login_user]", account.name)
        self.fill("[name=pass_user]", password or account.password)
        self.submit("form button[type=submit]")
        step(f"log in as {account.name} at {account.login_page}{' with a wrong password' if password else ''}: "
             f"now at {self.path}" + (f", message: {self.message()}" if self.message() else ""))
        return self.path

    def logout(self):
        self.submit(".logged-in-as a")
        step(f"log out: now at {self.path}")

    def errors(self):
        """Script errors and failed downloads since the last call, without those of other servers"""
        return [entry["message"].removeprefix(f"https://{HOST}")[:300] for entry in self.driver.get_log("browser")
                if entry["level"] == "SEVERE" and HOST in entry["message"]]

    def look(self):
        """Opens all tabs of the current page, on a PC and at the width of a phone, and returns what LOOK found"""
        found = self.driver.execute_async_script(LOOK, False)
        found["status"] = self.status
        found["errors"] = self.errors()
        self.driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride",
                                    {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        phone = self.driver.execute_async_script(LOOK, True)
        self.driver.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
        found["wide"] = [f"PC: {part}" for part in found["wide"]] + [f"phone: {part}" for part in phone["wide"]]
        return found
