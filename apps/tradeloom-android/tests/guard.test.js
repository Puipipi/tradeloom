// Synthetic DOM events only. No browser, network, form contents or Android runtime.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source=fs.readFileSync('res/raw/guard.js','utf8');
let checks=0;
function check(x){assert.ok(x);checks++;}
function fixture(path='/enterprise/orders/',rejected=false,markup='') {
  const location=new URL('https://portal.example'+path);
  let csp='', confirmCount=0, allow=false, warnings=0;
  const handlers={};
  const document={baseURI:location.href,head:{appendChild(e){csp=e.content;}},createElement(){return {};},
    querySelector(selectors){
      const choices=selectors.split(',').map(x=>x.trim());
      const key='.sourcing-page form[method="post"] > input[name="request_key"] + p[role="status"]';
      if (choices.includes(key) && markup.includes('class="sourcing-page"') &&
          /<form method="post"><input[^>]*name="action"[^>]*><input[^>]*name="request_key"[^>]*>\s*<p role="status">/.test(markup)) return {};
      return rejected && choices.includes('form[method=post] .errorlist') ? {} : null;
    },addEventListener(name,cb){handlers[name]=cb;}};
  const window={confirm(){confirmCount++;return allow;},alert(){warnings++;}};
  window.top=window;
  const context=vm.createContext({URL,document,window,location});
  vm.runInContext(source,context);
  function event(name,target,submitter) {
    let e={target,submitter,preventDefault(){this.defaultPrevented=true;},stopImmediatePropagation(){this.halted=true;}};
    handlers[name](e);return !!e.defaultPrevented;
  }
  function edit(type='text',method='post') {
    event('input',{get value(){throw Error('must not read entered values');},form:{method},
        matches(selector){if(selector.startsWith('textarea,'))return true;
          if(selector.startsWith('[type='))return ['password','hidden','button','submit'].includes(type);
          return type==='paste';}});
  }
  function click(href){
    const a={href,getAttribute(){return href;},hasAttribute(){return false;}};
    return event('click',{closest(){return a;}});
  }
  return {window,edit,click,event,csp,approve(){allow=true;},count(){return confirmCount;},
      blocked(){return warnings;},rerun(){vm.runInContext(source,context);}};
}
const f=fixture();
check(f.csp.includes("form-action 'self'"));
check(f.window.__tlGuard());
f.edit('password');f.edit('hidden');f.edit('text','get');
check(f.window.__tlGuard());
f.edit();check(!f.window.__tlGuard());
f.rerun();check(!f.window.__tlGuard());
check(f.click('/enterprise/new/'));check(f.count()===1);
check(!f.click('#quick-report'));check(f.count()===1);
check(f.click('https://other.example/'));check(f.blocked()===1);
check(!f.event('submit',{method:'post',action:'/enterprise/orders/?tab=report'}));
check(f.event('submit',{method:'get',action:'/enterprise/'}));
check(f.event('submit',{method:'post',action:'https://other.example/'}));
check(f.event('submit',{method:'post',action:'/enterprise/'},{hasAttribute(){return true;},formAction:'http://other.example'}));
check(f.click('intent://other.example/'));
f.approve();check(!f.click('/enterprise/'));
const a=fixture('/accounts/login/');a.edit();check(a.window.__tlGuard());
check(!fixture('/enterprise/orders/',true).window.__tlGuard());
const paste=fixture();paste.edit('paste','get');check(!paste.window.__tlGuard());
// Recovered HTML is already dirty before the first edit. Key presence alone is insufficient.
for(const action of ['add_reply','create_customer_quote']) {
  const open='<main class="sourcing-page"><form method="post"><input type="hidden" name="action" value="'+action+'">'+
             '<input type="hidden" name="request_key" value="fixture">';
  const status='<p role="status">复核后提交</p>';
  const tail='<input name="field" value="test-only"></form></main>';
  const draft=fixture('/enterprise/sourcing/',false,open+status+tail);
  for (const nav of ['back','refresh','factory']) {
    check(draft.window.__tlGuard()===false);
    check(draft.click('/enterprise/'+nav+'/'));
    check(draft.window.__tlGuard()===false);
  }
  check(draft.count()===3);
  check(fixture('/enterprise/sourcing/',false,open+tail).window.__tlGuard()===true);
  check(fixture('/enterprise/sourcing/',false,status+open+tail).window.__tlGuard()===true);
  check(fixture('/enterprise/sourcing/',false,open+'<span></span>'+status+tail).window.__tlGuard()===true);
  check(fixture('/enterprise/sourcing/',false,open.replace('sourcing-page','other')+status+tail).window.__tlGuard()===true);
  check(fixture('/enterprise/sourcing/',false,open.replace('post','get')+status+tail).window.__tlGuard()===true);
}
console.log('PASS '+checks+' synthetic DOM checks: draft signals, confirmation, post actions, origin boundaries');
