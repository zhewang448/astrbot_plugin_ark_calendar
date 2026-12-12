"""Exercise dashboard pages with an isolated SDK and no network requests."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parents[1]
BRIDGE = r"""
const at=n=>new Date(Date.now()+n*86400000).toISOString();
const state={generated:at(0),date:at(0).slice(0,10),quality:'fresh',timeline:[
["孤星 · 复刻",-3,4],["联合行动 · 第十二期",-2,7,1],["危机合约 · 潮曦作战",1,11],["中坚寻访",4,18,1],["生息演算 · 沙中之火",-6,20],["跨年欢庆 · 前夜",6,10],["标准寻访",-.2,2,1]
].map(([name,start,end,p])=>({name,kind:p?"gacha":"activity",type:p?"标准寻访":"限时活动",start:at(start),end:at(end),six:p?["能天使","闪灵"]:[],five:[],four:[],weighted:[],choices:[],image:true})),history:[{sid:"demo:group:1",id:"retry",time:at(-1),success:false,attempts:2,kind:"weekly"}],pending:['retry'],settings:{theme:"rhodes",sections:["today_ops","birthday","events","pools","pool_details"]},status:{state:"valid"},subscriptions:[],watches:[],targets:[],sources:[{name:"活动数据",status:"fresh",ok:true,time:at(0)}],requests:Array.from({length:35},(_,i)=>({host:"prts.wiki",status:i===20?"error":"ok",ms:Math.floor(280+200*Math.sin(i*13)+50*Math.sin(i*4)),time:at(0)}))};
window.AstrBotPluginPage={ready:async()=>{},apiGet:async()=>structuredClone(state),apiPost:async(path,body)=>{window.body=body;if(body.action==="save")state.settings={theme:body.theme,sections:body.sections};return {message:"完成",content:"BEGIN:VCALENDAR",date:state.date}}};
"""
THEME_MOCK = r"""
(() => {
 const sdk=window.AstrBotPluginPage, get=sdk.apiGet, post=sdk.apiPost;
 sdk.onContext=handler=>{window.setHost=dark=>{
    document.documentElement.dataset.theme=dark?"dark":"light";
    handler({isDark:dark});
 }; window.setHost(false)};
 sdk.apiGet=async(p,q)=>p==="page/appearance"?{mode:sessionStorage.mode||"dark"}:get(p,q);
 sdk.apiPost=async(p,b)=>{
    if(p!=="page/appearance")return post(p,b);
    sessionStorage.mode=b.mode;return b;
 };
})();
"""
OUTPUT = Path(sys.argv[1])
OUTPUT.mkdir(exist_ok=True, parents=True)
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    for style in ("calendar",):
        for width in (1440, 390):
            page = browser.new_page(
                viewport={"width": width, "height": 950},
                reduced_motion="reduce" if width == 390 else "no-preference",
            )
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script(BRIDGE + THEME_MOCK)
            page.route(
                "**/*",
                lambda route: route.fulfill(
                    path=REPO / "pages" / route.request.url.split("test.local/")[-1]
                ),
            )
            page.goto(f"https://test.local/{style}/index.html")
            click = page.locator

            def capture(name):
                """Record layout once entry animations have settled.

                Args:
                    name: Output screenshot stem.
                """
                page.wait_for_timeout(580)
                assert not errors, errors
                assert page.evaluate(
                    "document.documentElement.scrollWidth<=innerWidth"
                ), (name, width)
                page.screenshot(
                    path=OUTPUT / f"{style.split('/')[-1]}-{width}-{name}.png"
                )

            click(".trow").first.wait_for()
            capture("home")
            for appearance in ("light", "dark"):
                click("#choose-mode").click()
                click(f"[data-mode={appearance}]").click()
                page.wait_for_function(
                    "v=>document.documentElement.dataset.appearance===v", arg=appearance
                )
                page.evaluate("v=>setHost(v==='light')", appearance)
                assert (
                    page.evaluate("document.documentElement.dataset.theme")
                    == appearance
                )
                capture("home-" + appearance)

            assert click(".plot").first.bounding_box()["width"] > 180
            click(".trow").first.click()
            click("#cancel").click()
            with page.expect_download():
                click("[data-act=ics]").click()
            for name in ("sources", "cache", "subscriptions", "push"):
                click(f"[data-view={name}]").click()
            click("[data-act=retry]").click()
            click("#confirm").click()
            page.wait_for_function("window.body?.confirmed")
            click("[data-view=settings]").click()
            click("#theme").select_option("night")
            click("[data-act=down]").first.click()
            capture("settings")
            click("[data-act=save]").click()
            page.wait_for_function(
                "window.body?.theme==='night'&&window.body.sections[0]==='birthday'"
            )
            assert not errors, errors
            print(style, width, "passed")
            page.reload()
            page.wait_for_function(
                "document.documentElement.dataset.appearance==='dark'"
            )
            click("#choose-mode").click()
            click("[data-mode=auto]").click()
            page.wait_for_function(
                "document.documentElement.dataset.appearance==='auto'"
            )
            for dark in (True, False):
                page.evaluate("v=>setHost(v)", dark)
                assert page.evaluate("document.documentElement.dataset.theme") == (
                    "dark" if dark else "light"
                )
            assert not errors, errors
            page.close()
    browser.close()
