import worker from './worker.mjs'
import assert from 'node:assert/strict'
let env={},nonce,active=true
const send=(p,cookie='',method='GET')=>worker.fetch(new Request('https://studio.test/api/'+p,{method,headers:{Origin:'https://studio.test',Cookie:cookie}}),env)
assert.equal((await (await send('plan')).json()).ready,false)
env={ELI_STRIPE_PRICE:'price_test',ELI_STRIPE_KEY:'test'}
global.fetch=async (url,opt)=>{
 if(opt.body){nonce=opt.body.get('client_reference_id');return Response.json({url:'https://checkout.stripe.com/test'})}
 return Response.json({client_reference_id:nonce,status:'complete',mode:'subscription',customer:'customer',subscription:{status:active?'active':'canceled',items:{data:[{price:{id:'price_test'}}]}}})
}
let r=await send('checkout','','POST')
const start=r.headers.get('set-cookie').split(';')[0]
assert.equal((await send('return?session_id=cs_test_abc')).status,403)
r=await send('return?session_id=cs_test_abc',start)
assert.equal(r.status,303)
let c=r.headers.get('set-cookie').split(';')[0]
assert.equal((await (await send('plan',c)).json()).tracks,64)
active=false
assert.equal((await (await send('plan',c)).json()).tracks,16)
console.log('Mock checkout, access and cancellation passed')
