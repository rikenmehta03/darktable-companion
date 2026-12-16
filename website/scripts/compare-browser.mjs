// Optional end-to-end check of the built client. No account, server or photos required.
import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const bundle = await readFile(new URL("../dist-fixture/server/index.js",import.meta.url));
const {default:worker} = await import("data:text/javascript;base64,"+bundle.toString("base64"));
const browser = await chromium.launch({executablePath:process.env.CHROME_PATH});
try {
  const page = await browser.newPage({hasTouch:true, viewport:{width:1280,height:800}});
  page.setDefaultTimeout(5000);
  const origin = "https://fixture.invalid";
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  const photos = [1,2].map(n=>({
    imgid:n, group:n, key:"start-"+n, photo:n+".CR3", title:n+".CR3", at:100+n
  }));
  const activity = [{id:"later",kind:"preview",ref:1,at:300,hash:"edit"}];
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method()!=="GET" || url.origin!==origin) {
      errors.push("Unexpected "+req.method()+" "+url.pathname);
      return route.abort();
    }
    const path = url.pathname;
    if (path==="/api/library/photos") return route.fulfill({json:{items:photos}});
    if (path==="/api/library/activity") return route.fulfill({json:{items:activity}});
    if (path.startsWith("/api/library/")) {
      const h = path.endsWith("start-2") ? 900 : 400;
      const fill = path.endsWith("later") ? "navy" : "orange";
      const body = `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="${h}"><rect width="600" height="${h}" fill="${fill}"/></svg>`;
      return route.fulfill({contentType:"image/svg+xml",body});
    }
    if (path==="/missing") return route.fulfill({status:404});
    const headers = {"oai-authenticated-user-id":"fixture"};
    const res = await worker.fetch(new Request(req.url(),{headers}),{});
    return route.fulfill({status:res.status,headers:Object.fromEntries(res.headers),body:Buffer.from(await res.arrayBuffer())});
  });

  const click = selector => page.locator(selector).first().click();
  const ready = () => page.waitForSelector(".compare-images[data-ready=true]");
  const slider = page.getByRole("slider",{name:"Comparison divider"});
  const images = page.locator(".compare-images img");
  const paths = () => images.evaluateAll(list=>list.map(img=>new URL(img.src).pathname));
  const boxes = () => images.evaluateAll(list=>list.map(img=>img.getBoundingClientRect().toJSON()));
  await page.goto(origin+"/");
  await click(".cover");
  await click(".frame-row:last-child");
  await click(".compare-open");
  assert.equal(await page.locator(".candidate:disabled").count(),1);
  await click(".candidate:enabled");
  await ready();
  const original = ["/api/library/saved/start-1","/api/library/preview/later"];
  assert.deepEqual(await paths(),original);
  const [a,b] = await boxes();
  assert.deepEqual(a,b);
  await page.mouse.move(a.x+a.width*.5,a.y+a.height/2);
  await page.mouse.down();
  await page.mouse.move(a.x+a.width*.75,a.y+a.height/2);
  await page.mouse.up();
  assert.equal(await slider.inputValue(),"75");
  await slider.press("ArrowLeft");
  assert.equal(await slider.inputValue(),"74");
  await click(".compare-modes button:last-child");
  const [left,right] = await boxes();
  assert.ok(left.right<=right.left && left.width>0 && right.width>0);
  await click(".swap");
  assert.deepEqual(await paths(),original.toReversed());
  await click(".compare-modes button:first-child");
  assert.equal(await slider.inputValue(),"74");

  await click(".pair-choice");
  await page.keyboard.press("Escape");
  assert.deepEqual(await paths(),original.toReversed());
  await click(".pair-choice");
  await page.selectOption(".original-select select","raw-2");
  await click(".candidate");
  await ready();
  await page.waitForSelector(".crop-note");
  await images.first().evaluate(img=>img.src="/missing");
  await page.waitForSelector(".compare-message");
  assert.equal(await slider.count(),0);
  await click(".compare-message button");
  await ready();
  assert.deepEqual(await paths(),["/api/library/saved/start-2",original[0]]);

  const cdp = await page.context().newCDPSession(page);
  for (const [width,height] of [[390,844],[320,640],[844,390]]) {
    await page.setViewportSize({width,height});
    const r = await slider.boundingBox();
    const touch = (type,x) => cdp.send("Input.dispatchTouchEvent",{
      type, touchPoints:x===undefined?[]:[{x:r.x+x*r.width,y:r.y+r.height/2}]
    });
    await touch("touchStart",.5);
    await touch("touchMove",.3);
    await touch("touchEnd");
    await page.waitForFunction(()=>Math.abs(Number(document.querySelector(".divider-range").value)-30)<=1);
    await click(".compare-modes button:last-child");
    const [l,rhs] = await boxes();
    assert.ok(l.left>=0 && l.right<=rhs.left && rhs.right<=width && rhs.bottom<=height);
    await click(".compare-modes button:first-child");
  }
  await page.keyboard.press("Escape");
  assert.equal(await page.locator(".compare-window").count(),0);
  assert.equal(await page.locator("dialog.viewer[open] .canvas img").getAttribute("src"),original[0]);
  assert.deepEqual(errors,[]);
  console.log("Preview comparison passed with desktop, keyboard and touch input.");
} finally {
  await browser.close();
}
