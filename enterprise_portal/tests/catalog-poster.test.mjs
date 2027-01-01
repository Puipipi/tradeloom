import test from "node:test";
import assert from "node:assert/strict";
import {createRequire} from "node:module";
import {readFileSync} from "node:fs";
import {runInContext} from "node:vm";
const require = createRequire(import.meta.url);
const {JSDOM} = require(process.env.TRADELOOM_DOM_MODULE || "jsdom");
const {createCanvas, ImageData, loadImage} = require(process.env.TRADELOOM_CANVAS_MODULE || "@napi-rs/canvas");
const tick = () => new Promise(resolve => setImmediate(resolve));
const read = path => readFileSync(new URL("../"+path,import.meta.url),"utf8");

async function setup(t) {
  const dom = new JSDOM(read("templates/enterprise_portal/catalog_images.html").replace(/{%.*?%}/g,""),{runScripts:"outside-only"});
  t.after(()=>dom.window.close());
  const w=dom.window, $=id=>w.document.getElementById(id);
  const fire=(id,type)=>$(id).dispatchEvent(new w.Event(type,{bubbles:true}));
  const edit=(id,text,type="input")=>{ $(id).value=text; fire(id,type); };
  const downloads=[], urls=new Map(), canvases=new WeakMap(), labels=[];
  const get=el=>{
    let c=canvases.get(el);
    if (!c || c.width!==el.width || c.height!==el.height) {
      c=createCanvas(el.width,el.height);
      canvases.set(el,c);
    }
    return c;
  };
  w.ImageData=ImageData;
  w.fetch=()=>assert.fail("unexpected connection");
  w.requestAnimationFrame=fn=>queueMicrotask(fn);
  w.HTMLCanvasElement.prototype.getContext=function(){
    const el=this;
    return new Proxy({},{
      get(_,key){
        const c=get(el).getContext("2d");
        if(key==="drawImage") return (source,...args)=>c.drawImage(canvases.get(source)||source,...args);
        if(key==="fillText") return (text,...args)=>{labels.push(text);c.fillText(text,...args);};
        return typeof c[key]==="function" ? c[key].bind(c) : c[key];
      },
      set(_,key,v){get(el).getContext("2d")[key]=v;return true;},
    });
  };
  w.HTMLCanvasElement.prototype.toBlob=function(fn,type){
    const bytes=get(this).toBuffer(type);
    queueMicrotask(()=>fn({bytes,type}));
  };
  let serial=0;
  w.URL.createObjectURL=blob=>{const key="blob:synthetic-"+(++serial);urls.set(key,blob);return key;};
  w.URL.revokeObjectURL=key=>urls.delete(key);
  w.HTMLAnchorElement.prototype.click=function(){ downloads.push([this.download,urls.get(this.href).bytes]); };
  w.createImageBitmap=async file=>Object.assign(await loadImage(file.bytes), {close() {}});
  $("fabric-canvas").getBoundingClientRect=()=>({left:0,top:0,width:64,height:64});
  for(const script of ["catalog-images","material-surface","material-preview","material-promotion","catalog-poster"])
    runInContext(read("static/enterprise_portal/"+script+".js"),dom.getInternalVMContext(),{filename:script});
  const pick=async (slot,colour)=>{
    const canvas=createCanvas(64,64), c=canvas.getContext("2d");
    c.fillStyle=colour;c.fillRect(0,0,64,64);
    const bytes=canvas.toBuffer("image/png");
    const file={name:"private-customer.png",size:bytes.length,bytes,arrayBuffer:async()=>bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength)};
    const el=$("fabric-"+slot);
    Object.defineProperty(el,"files",{configurable:true,value:[file]});
    await el.onchange({target:el});
    await tick();
  };
  await pick("base","#0647a9");
  edit("promo-product","丝带");
  edit("promo-material","红色色丁");
  edit("promo-code","SKU-PRIVATE");
  edit("promo-spec","宽 25 mm");
  $("promo-bilingual").click();
  const preview=async (button="poster-make")=>{
    $(button).click();
    await tick();
    assert.ok($("poster-image").hasAttribute("src"),$("poster-status").textContent);
    fire("poster-image","load");
    assert.equal($("poster-check").disabled,false);
    assert.equal($("poster-download").disabled,true);
    $("poster-check").click();
    assert.equal($("poster-download").disabled,false);
  };
  return {$,w,edit,fire,pick,preview,downloads,labels,urls};
}

test("photo download decodes to the reviewed bilingual card and preserves the product",async t=>{
  const {$,preview,downloads,labels,urls}=await setup(t);
  await preview();
  const previewBytes=urls.get($("poster-image").src).bytes;
  $("poster-download").click();
  assert.equal(downloads.length,1);
  const [name,bytes]=downloads[0];
  assert.equal(name,"产品推广-实拍.png");
  assert.deepEqual(bytes,previewBytes);
  assert.equal(bytes.readUInt32BE(0),0x89504e47);
  const png=await loadImage(bytes);
  assert.deepEqual([png.width,png.height],[1080,1350]);
  const card=createCanvas(1080,1350), c=card.getContext("2d");
  c.drawImage(png,0,0);
  assert.deepEqual([...c.getImageData(540,370,1,1).data],[6,71,169,255]);
  assert.match(labels.join(" "),/丝带.*Ribbon.*25 mm.*PRODUCT PHOTO/);
  assert.doesNotMatch(labels.join(" "),/private-customer/);
});

test("projected material uses the clean mapped frame, labels the simulation and resets on changes",async t=>{
  const {$,w,edit,pick,preview,labels,downloads}=await setup(t);
  await pick("swatch","#b33217");
  for(const [clientX,clientY] of [[1,1],[63,1],[63,63],[1,63]])
    $("fabric-canvas").dispatchEvent(new w.MouseEvent("click",{clientX,clientY}));
  await tick();
  edit("poster-kind","mockup","change");
  await preview();
  $("poster-download").click();
  assert.match(labels.join(" "),/模拟效果.*DIGITAL MOCKUP/);
  const png=await loadImage(downloads[0][1]);
  const c=createCanvas(png.width,png.height).getContext("2d");
  c.drawImage(png,0,0);
  const frame=$("fabric-canvas").posterFrame("mockup");
  assert.deepEqual([...c.getImageData(540,370,1,1).data],[...frame.data.slice(32*65*4,32*65*4+4)]);
  $("fabric-compare").click();
  assert.equal($("poster-download").disabled,true);
  $("poster-make").click();
  assert.equal($("poster-image").hidden,true);
});

test("structured text-only import is scoped, locally reviewed, stale and unsupported claims rejected",async t=>{
  const {$,edit,preview,downloads,labels}=await setup(t);
  $("poster-prepare").click();
  assert.equal($("poster-brief").value,"");
  $("poster-consent").click();
  $("poster-prepare").click();
  const brief=$("poster-brief").value;
  assert.match(brief,/红色色丁/);
  assert.doesNotMatch(brief,/SKU-PRIVATE|private-customer|25 mm|data:image/);
  const token=JSON.parse(brief.split("示例：").pop())[0];
  for(const bad of [[token,"split","ink","Guaranteed sales",3],[token,"split","clay",1,2,3],["stale","split","ink",1,1]]){
    edit("poster-answer",JSON.stringify(bad));
    $("poster-apply").click();
    assert.equal($("poster-check").disabled,true);
  }
  const answer=JSON.stringify([token,"split","pine",2,1]);
  edit("poster-answer",answer);
  await preview("poster-apply");
  assert.match(labels.join(" "),/配色灵感.*Tell us about your colour ideas/);
  $("poster-download").click();
  assert.equal((await loadImage(downloads[0][1])).width,1600);
  assert.doesNotMatch($("promo-en-body").value,/your colour ideas/);
  edit("promo-material","白色色丁");
  assert.equal($("poster-brief").value,"");
  assert.equal($("poster-download").disabled,true);
  edit("poster-answer",answer);
  $("poster-apply").click();
  assert.equal($("poster-check").disabled,true);
});

test("no stale or unreviewed download after edits, same-name replacement or async work",async t=>{
  const {$,edit,preview,pick,downloads}=await setup(t);
  await preview();
  $("promo-en-body").value="silently changed";
  $("poster-download").click();
  assert.equal(downloads.length,0);
  await preview();
  await pick("base","#000000");
  $("poster-download").click();
  assert.equal(downloads.length,0);
  $("poster-make").click();
  edit("poster-layout","split","change");
  await tick();
  assert.equal($("poster-image").hidden,true);
  $("photo-form").elements.purpose.value="exclusive";
  $("poster-make").click();
  assert.match($("poster-status").textContent,/水印/);
});
test("copy is never silently cropped or interpreted as markup",async t=>{
  const {$,edit,urls}=await setup(t);
  edit("promo-product","<script>supplier</script>");
  edit("promo-en-product","Ribbon");
  $("poster-make").click();
  assert.match($("poster-status").textContent,/纯文字/);
  edit("promo-product","丝带");
  edit("promo-en-body","Long copy ".repeat(49));
  $("poster-make").click();
  await tick();
  assert.equal(urls.size,0);
  assert.match($("poster-status").textContent,/过长/);
  assert.equal($("poster-check").disabled,true);
});

test("art direction cannot be reused after opt-out, a fresh brief or a blank translation",async t=>{
  const {$,edit}=await setup(t);
  $("poster-consent").click();
  $("poster-prepare").click();
  const old=$("poster-brief").value.split("示例：").pop();
  $("poster-prepare").click();
  edit("poster-answer",old);
  $("poster-apply").click();
  assert.match($("poster-status").textContent,/编号/);
  $("poster-consent").click();
  assert.equal($("poster-brief").value,"");
  assert.equal($("poster-answer").value,"");
  edit("promo-en-material","");
  $("poster-make").click();
  assert.match($("poster-status").textContent,/中英文/);
  assert.equal($("poster-check").disabled,true);
});

function providerFixture(page) {
  const {w,$}=page, calls=[];
  const csrf=w.document.createElement("input");
  csrf.name="csrfmiddlewaretoken";
  csrf.value="synthetic-form-token";
  $("photo-form").appendChild(csrf);
  w.fetch=(path,opts)=>new Promise(resolve=>calls.push({path,opts,resolve}));
  const send=()=>{
    $("poster-once").click();
    $("poster-request").click();
    return calls[calls.length-1];
  };
  const respond=async (call, data={selection:{layout:"split",palette:"clay",heading:1,invitation:3}},ok=true)=>{
    call.resolve({ok,json:async()=>data});
    await tick();
  };
  return {calls,send,respond};
}

test("one consent sends only approved hand-entered facts, PNG uses the returned bilingual selection",async t=>{
  const page=await setup(t);
  const {$,fire,labels,downloads}=page;
  const {calls,send,respond}=providerFixture(page);
  assert.equal($("poster-request").disabled,true);
  assert.match($("poster-public").textContent,/丝带.*红色色丁/);
  $("poster-request").click();
  assert.equal(calls.length,0);
  const request=send();
  assert.equal(calls.length,1);
  assert.equal($("poster-once").checked,false);
  assert.equal($("poster-request").disabled,true);
  assert.deepEqual(Object.fromEntries(request.opts.body),{action:"promotion_idea",consent:"public_text_once",product:"丝带",material:"红色色丁"});
  assert.equal(request.opts.headers["X-CSRFToken"],"synthetic-form-token");
  assert.equal(request.opts.mode,"same-origin");
  assert.equal(request.opts.redirect,"error");
  await respond(request);
  assert.ok($("poster-image").hasAttribute("src"),$("poster-status").textContent);
  fire("poster-image","load");
  assert.match($("poster-status").textContent,/AI 建议/);
  assert.match(labels.join(" "),/Texture in focus.*Let us know the dimensions/);
  assert.equal($("poster-download").disabled,true);
  $("poster-check").click();
  $("poster-download").click();
  assert.equal(downloads.length,1);
  assert.equal((await loadImage(downloads[0][1])).width,1600);
  $("poster-request").click();
  assert.equal(calls.length,1);
  assert.equal($("poster-brief").value,"");
});

test("opt-out, catalog facts, silent changes and cancelled or late responses cannot direct a card",async t=>{
  const page=await setup(t);
  const {$,edit}=page;
  const {calls,send,respond}=providerFixture(page);
  $("poster-once").click();
  $("poster-once").click();
  $("poster-request").click();
  assert.equal(calls.length,0);
  $("promo-product").readOnly=true;
  send();
  assert.equal(calls.length,0);
  $("promo-product").readOnly=false;
  edit("promo-product","丝带");
  $("poster-once").click();
  $("promo-material").value="白色色丁";
  $("poster-request").click();
  assert.equal(calls.length,0);
  edit("promo-material","红色色丁");
  const old=send();
  edit("promo-material","白色色丁");
  assert.equal(old.opts.signal.aborted,true);
  const current=send();
  await respond(old);
  assert.equal($("poster-image").hidden,true);
  $("poster-cancel").click();
  assert.equal(current.opts.signal.aborted,true);
  await respond(current);
  assert.equal($("poster-image").hasAttribute("src"),false);
  assert.equal($("poster-download").disabled,true);
});

test("unconfigured or unsupported provider leaves the existing local preview available",async t=>{
  const page=await setup(t);
  const {$,preview}=page;
  const {send,respond}=providerFixture(page);
  await respond(send(),{error:"not_configured"},false);
  assert.match($("poster-status").textContent,/未配置/);
  assert.equal($("poster-download").disabled,true);
  await respond(send(),{selection:{layout:"stack",palette:"pine",heading:1,invitation:3,other:"<b>fake</b>"}});
  assert.doesNotMatch($("poster-status").textContent,/fake/);
  assert.equal($("poster-image").hasAttribute("src"),false);
  await preview();
  assert.match($("poster-status").textContent,/本地排版/);
});
