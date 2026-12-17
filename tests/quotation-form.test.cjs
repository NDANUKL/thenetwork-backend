const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
function setup() {
 const handlers = {}, notices = [], dialogs = [], locals = {'DD Quotation Item': {}};
 const frappe = {
  xcall:async()=>[['BUILD-MILESTONE','Verify a milestone',150]],
  ui:{form:{on:(dt,h)=>Object.assign(handlers[dt] ||= {},h)},Dialog:class {
    constructor(options){dialogs.push(options);}
    show(){}
    hide(){}
  }},
  boot:{dd_native_handover_active:true},
  model:{set_value:async(dt,n,key,value)=>Object.assign(locals[dt][n],typeof key==='object'?key:{[key]:value})},
  db:{get_value:async()=>({message:{deadline:'2026-11-10'}})},msgprint:m=>notices.push(m),throw:m=>{throw Error(m);}};
 vm.runInNewContext(fs.readFileSync('fieldpulse/fieldpulse/doctype/dd_quotation/dd_quotation.js','utf8'),{frappe,locals,__:s=>s});
 const rows = ['a','b'].map((name,i)=>locals['DD Quotation Item'][name]={name,doctype:'DD Quotation Item',field_request:'project-'+i});
 const frm = {doc:{items:rows,request:'request',status:'Draft',pricing_mode:'Live - USD project pricing',currency:'USD',discount_value:10,discount_type:'Fixed amount'},
  is_new:()=>false,set_query:(_f,_t,q)=>{frm.query=q;},set_value:async(k,v)=>Object.assign(frm.doc,typeof k==='object'?k:{[k]:v}),refresh_field(){},set_df_property(){},dirty(){}};
 return {frm,rows,notices,dialogs,parent:handlers['DD Quotation'],child:handlers['DD Quotation Item']};
}
test('picker excludes selected projects and duplicate entry is cleared',async()=>{
 const {frm,rows,notices,parent,child}=setup();parent.setup(frm);
 assert.deepEqual(JSON.parse(JSON.stringify(frm.query(null,null,'b').filters)),{diaspora_request:'request',name:['not in',['project-0']]});
 rows[1].field_request=rows[0].field_request;
 assert.throws(()=>parent.validate(frm),/only once/);
 await child.field_request(frm,'DD Quotation Item','b');
 assert.equal(rows[1].field_request,null);assert.equal(notices.length,1);
});
test('picker applies catalog and custom rates and previews student discount',async()=>{
 const {frm,rows,dialogs,parent,child}=setup();
 await child.choose_price(frm,'DD Quotation Item','a');
 const preset=dialogs[0].fields[0].options.split('\n')[1];
 assert.match(preset,/BUILD-MILESTONE.*150.*Verify a milestone/);
 await dialogs[0].primary_action({service:preset});
 await child.choose_price(frm,'DD Quotation Item','b');
 await dialogs[1].primary_action({service:'Custom price',manual_rate:100});
 assert.equal(rows[0].rate,150);assert.equal(rows[1].service_code,'CUSTOM');
 frm.doc.is_student=1;frm.doc.student_discount=20;
 parent.student_discount(frm);
 assert.equal(frm.doc.subtotal,250);assert.equal(frm.doc.discount_amount,30);
 assert.equal(frm.doc.total,255.2);assert.equal(frm.doc.deposit_amount,127.6);
 frm.doc.is_student=0;await parent.is_student(frm);
 assert.equal(frm.doc.student_discount,0);assert.equal(frm.doc.discount_amount,10);
});
test('explicit legacy currency conversion clears both discounts',async()=>{
 const {frm,parent}=setup();
 Object.assign(frm.doc,{currency:'KES',student_discount:10});
 await parent.pricing_mode(frm);
 assert.equal(frm.doc.currency,'USD');assert.equal(frm.doc.discount_value,0);
 assert.equal(frm.doc.student_discount,0);
});
test('row currency formatting follows quotation currency',()=>{
 const meta=JSON.parse(fs.readFileSync('fieldpulse/fieldpulse/doctype/dd_quotation_item/dd_quotation_item.json','utf8'));
 for(const name of ['rate','amount'])assert.equal(meta.fields.find(f=>f.fieldname===name).options,'currency');
});
