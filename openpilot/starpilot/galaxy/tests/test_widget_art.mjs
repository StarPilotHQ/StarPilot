import assert from 'node:assert/strict'
import {deflateSync} from 'node:zlib'
import {LayoutPreviewFeed,PreviewQueue} from '../web/js/layout-preview.js'
import {widgetArtMetadata} from '../web/js/widget-art.js'
import {LayoutWidgetPreview, OnroadLayoutPage} from '../web/js/onroad-layout.js'
function chunk(kind, bytes) {
  const body=Buffer.concat([Buffer.from(kind),bytes]);let crc=0xffffffff
  for(const byte of body){crc^=byte;for(let i=0;i<8;i++)crc=(crc>>>1)^(crc&1?0xedb88320:0)}
  const size=Buffer.alloc(4),sum=Buffer.alloc(4);size.writeUInt32BE(bytes.length);sum.writeUInt32BE((crc^0xffffffff)>>>0)
  return Buffer.concat([size,body,sum])
}
const meta={version:1,width:2,height:1,sprites:{conditional_mode:{x:0,y:0,width:2,height:1}}}
function image(metadata=meta,text=true){
  const header=Buffer.alloc(13);header.writeUInt32BE(2);header.writeUInt32BE(1,4);header[8]=8;header[9]=6
  return new Blob([Buffer.concat([Buffer.from([137,80,78,71,13,10,26,10]),chunk('IHDR',header),
    ...(text?[chunk('tEXt',Buffer.from('starpilot-widget-art\0'+JSON.stringify(metadata)))]:[]),
    chunk('IDAT',deflateSync(Buffer.from([0,255,255,255,255,0,0,0,0]))),chunk('IEND',Buffer.alloc(0))])],{type:'image/png'})
}
assert.deepEqual(await widgetArtMetadata(image()),meta)
// A proxy that re-encodes the PNG drops the tEXt chunk; the header still carries the sheet.
const stripped=image(meta,false),header=Buffer.from(JSON.stringify(meta)).toString('base64')
assert.deepEqual(await widgetArtMetadata(stripped,header),meta,'Sprite sheet survives a proxy that strips PNG text')
await assert.rejects(widgetArtMetadata(stripped,null),/metadata/)
assert.deepEqual(await widgetArtMetadata(image(),'image/png'),meta,'A malformed header falls back to the PNG chunk')
await assert.rejects(widgetArtMetadata(stripped,Buffer.from(JSON.stringify({...meta,width:3})).toString('base64')))
for(const bad of [{...meta,width:3},{...meta,sprites:{conditional_mode:{x:1,y:0,width:2,height:1}}},
 {...meta,sprites:{conditional_mode:{x:0,y:0,width:NaN,height:1}}},
 {...meta,sprites:{conditional_mode:{x:0,y:0,width:2,height:1,offsetY:-32}}},
 {...meta,sprites:{conditional_mode:{x:0,y:0,width:2,height:1,offsetX:1}}}])await assert.rejects(widgetArtMetadata(image(bad)))
await assert.rejects(widgetArtMetadata(new Blob(['not PNG'])))
for (const [id, offsetX, offsetY] of [['speed_limit', -182.5, -12.5], ['speed_limit', -2, 0], ['cruise_limits', 0, -12.5]]) {
  const native = {...meta, sprites: {[id]: {x:0,y:0,width:2,height:1,offsetX,offsetY,visible:false}}}
  assert.deepEqual(await widgetArtMetadata(image(native)), native)
}
for (const rect of [{offsetX:-193}, {offsetY:-14}, {visible:'false'}]) {
  await assert.rejects(widgetArtMetadata(image({...meta,sprites:{speed_limit:{x:0,y:0,width:2,height:1,...rect}}})))
}
for (const id of ['max_speed', 'speed_limit', 'model_confidence', 'conditional_mode', 'weather']) {
  const moved = {...meta, sprites: {[id]: {x:0,y:0,width:2,height:1,offsetX:156,offsetY:160,horizon:true,ink:[0,0,2,1]}}}
  assert.deepEqual(await widgetArtMetadata(image(moved)), moved)
}
for (const offsetY of [-19, -19.5, -20]) {
  const native = {...meta, sprites: {cruise_limits: {x:0,y:0,width:2,height:1,offsetY}}}
  assert.deepEqual(await widgetArtMetadata(image(native)), native)
}
for (const rect of [{offsetY:-20.01}, {offsetX:-2.01}, {x:1}, {width:3}]) {
  await assert.rejects(widgetArtMetadata(image({...meta,sprites:{cruise_limits:{x:0,y:0,width:2,height:1,...rect}}})))
}
const compactIds=['weather','max_speed','speed_limit','steering_wheel','conditional_mode','following_distance','model_confidence',
  'driver_monitor','rear_fog','driving_mode_descriptions','clock']
const complete={...meta,sprites:Object.fromEntries(compactIds.map(id=>[id,{x:0,y:0,width:2,height:1,visible:true}]))}
assert.deepEqual(await widgetArtMetadata(image(complete)),complete)
const atCapacity={...complete,sprites:{...complete.sprites,...Object.fromEntries(
  Array.from({length:13},(_,i)=>[`extra_${String.fromCharCode(97+i)}`,{x:0,y:0,width:2,height:1,visible:true}]))}}
assert.deepEqual(await widgetArtMetadata(image(atCapacity)),atCapacity)
await assert.rejects(widgetArtMetadata(image({...atCapacity,sprites:{...atCapacity.sprites,extra:{x:0,y:0,width:2,height:1}}})))
const flush=async()=>{for(let i=0;i<20;i++)await Promise.resolve()}
function fixture() {
  const updates=[],requests=[],timers=new Map(),revoked=[];let next=0,url=0,unauthorized=0
  const options={art:true,publish:value=>updates.push(value),unauthorized:()=>unauthorized++,
    fetcher:(address,options)=>new Promise(resolve=>requests.push({address,options,resolve})),
    later:(fn,delay)=>{timers.set(++next,{fn,delay});return next},cancelTimer:id=>timers.delete(id),
    urls:{createObjectURL:()=>`blob:${++url}`,revokeObjectURL:value=>revoked.push(value)}}
  const feed=new LayoutPreviewFeed(options)
  const tick=()=>{const [id,{fn}]=[...timers].at(-1);timers.delete(id);fn()}
  const answer=async(index,status=200,blob=image())=>{requests[index].resolve({status,ok:status===200,
    headers:{get:()=> 'image/png'},json:async()=>null,blob:async()=>blob});await flush()}
  return {feed,options,updates,requests,timers,revoked,tick,answer,get unauthorized(){return unauthorized}}
}
const {feed,updates,requests,timers,revoked,tick,answer}=fixture()
const document={version:6,layouts:{compact:{}},palette:{text:'#FFFFFFFF'}}
feed.start();feed.update(document,'compact','engaged');tick()
assert.equal(requests[0].address,'./api/ui/layout/preview');assert.equal(requests[0].options.credentials,'same-origin')
assert.equal(JSON.parse(requests[0].options.body).art,true)
await answer(0);assert.deepEqual(updates.at(-1).sprites,meta)
feed.update(document,'compact','engaged',true);assert.equal(feed.currentUrl,'blob:1','Drag retains mounted native art')
assert.equal(feed.pending,null,'Drag queues no native render');assert.equal(feed.timer,null,'Drag schedules no request timer')
assert.equal(requests.length,1,'Entering drag sends no native request')
feed.update(document,'compact','cem_stop_light');assert.equal(feed.currentUrl,'blob:1','Scene change retains art until its replacement arrives')
tick();feed.update(document,'large','cem_curve');assert.equal(requests[1].options.signal.aborted,true)
tick();await answer(1);assert.equal(requests.length,3);await answer(2);assert.equal(updates.at(-1).url,'blob:2')
feed.update(document,'compact','engaged')
assert.equal(feed.currentUrl,'blob:1','Returning to a profile restores its artwork immediately')
assert.equal(updates.at(-1).status,'ready');assert.equal(timers.size,0,'Unchanged cached artwork needs no request')
assert.equal(updates.findLast(update=>'profile' in update).profile,'compact','Cached artwork retains its screen identity')
assert.deepEqual(revoked,[],'Switching profiles keeps both mounted sheets alive')
feed.update(document,'large','braking');tick();await answer(3,503)
assert.equal(feed.currentUrl,'blob:2','A transient failure retains visible artwork')
assert.equal(updates.at(-1).status,'updating','One transient failure does not flash the unavailable message')
assert.equal([...timers.values()][0].delay,600,'A transient failure retries promptly')
tick();tick();await answer(4,503)
assert.equal(updates.at(-1).status,'unavailable','Persistent failures still report an outage')
tick()
assert.equal(updates.findLast(update=>update.status)?.status,'unavailable','Retry does not flicker the outage message')
tick();await answer(5)
assert.equal(updates.at(-1).status,'ready');assert.equal(feed.currentUrl,'blob:3')
assert.deepEqual(revoked,[],'Each scene keeps its own sheet')
feed.update(document,'large','cem_curve')
assert.equal(feed.currentUrl,'blob:2','Returning to a rendered scene shows its sheet immediately')
assert.equal(updates.at(-1).status,'ready');assert.equal(timers.size,0)
feed.update(document,'large','aol')
assert.equal(feed.currentUrl,'blob:2','An unrendered scene keeps the sheet on screen instead of outlines')
assert.equal(updates.findLast(update=>'url' in update).scene,'cem_curve')
assert.equal([...timers.values()][0].delay,0,'Scene changes skip the edit debounce')
feed.update(document,'large','braking');assert.equal(feed.currentUrl,'blob:3')
feed.pause();assert.equal(feed.active,false);assert.equal(feed.currentUrl,'blob:3')
feed.start();feed.update(document,'large','braking')
assert.equal(feed.currentUrl,'blob:3');assert.equal(timers.size,0,'Returning to a profile reuses matching artwork')
const edited={...document,palette:{text:'#FF0000FF'}}
feed.update(edited,'large','braking');tick()
assert.equal(feed.currentUrl,'blob:3','Draft edits keep artwork while rendering the new colors')
feed.pause();feed.start();feed.update(document,'compact','engaged');await answer(6)
assert.equal(feed.currentUrl,'blob:1','A late response after switching views cannot replace cached art')
assert.equal(updates.at(-1).status,'ready')
feed.stop();assert.deepEqual(revoked,['blob:1','blob:2','blob:3'])
assert.equal(feed.artCache.size,0);assert.equal(updates.at(-1).url,null)

for(const status of [429,503]){
  const cold=fixture();cold.feed.start();cold.feed.update(document,'compact','engaged');cold.tick();await cold.answer(0,status)
  assert.equal(cold.updates.at(-1).status,'updating','Cold-start transient failures also retry without flashing a warning')
  cold.tick();cold.tick();await cold.answer(1)
  assert.equal(cold.updates.some(update=>update.status==='unavailable'),false)
  assert.equal(cold.updates.at(-1).status,'ready');cold.feed.stop()
}
for(const status of [401,403]){
  const denied=fixture();denied.feed.start();denied.feed.update(document,'compact','engaged');denied.tick();await denied.answer(0)
  denied.feed.update(edited,'compact','engaged');denied.tick();await denied.answer(1,status)
  assert.equal(denied.feed.currentUrl,null,'Access denial releases retained artwork immediately')
  assert.equal(denied.feed.artCache.size,0)
  if(status===401){assert.equal(denied.unauthorized,1);assert.equal(denied.feed.active,false)}
  else assert.equal(denied.updates.at(-1).status,'unavailable')
  denied.feed.stop()
}

const stalled=fixture();stalled.feed.start();stalled.feed.update(document,'compact','engaged');stalled.tick();await stalled.answer(0)
stalled.feed.update(edited,'compact','engaged');stalled.tick();stalled.tick();await flush()
assert.equal(stalled.requests[1].options.signal.aborted,true)
assert.equal(stalled.feed.currentUrl,'blob:1','A timed-out refresh retains artwork')
assert.equal(stalled.updates.at(-1).status,'updating')
stalled.tick();stalled.tick();await stalled.answer(2)
assert.equal(stalled.updates.at(-1).status,'ready','A hung renderer can recover without discarding the last sheet')
stalled.feed.update(document,'compact','engaged');stalled.tick();await stalled.answer(3,200,new Blob(['invalid PNG']))
assert.equal(stalled.feed.currentUrl,'blob:2','Malformed replacement art cannot displace the last good sheet')
stalled.feed.stop()

// Art and backdrop share the device renderer: one request at a time, backdrop first.
{
  const queue=new PreviewQueue(),requests=[],timers=new Map();let next=0
  const options=extra=>({...extra,queue,publish(){},fetcher:(address,options)=>new Promise(resolve=>requests.push({options,resolve})),
    later:(fn,delay)=>{timers.set(++next,{fn,delay});return next},cancelTimer:id=>timers.delete(id),
    urls:{createObjectURL:()=>'blob:q',revokeObjectURL(){}}})
  const backdrop=new LayoutPreviewFeed(options({backdrop:true})),art=new LayoutPreviewFeed(options({art:true}))
  const run=()=>{for(const [id,{fn,delay}] of [...timers])if(delay<=200){timers.delete(id);fn()}}
  backdrop.start();art.start();backdrop.update(document,'compact','engaged');art.update(document,'compact','engaged')
  run()
  await flush();assert.equal(requests.length,1,'The second feed waits instead of being turned away as busy')
  assert.equal(JSON.parse(requests[0].options.body).art,'backdrop')
  assert.equal([...timers.values()].filter(t=>t.delay>=7000).length,1,'Only the feed holding the renderer runs a response clock; waiting its turn costs no budget')
  backdrop.update(document,'compact','aol');run()
  await flush();assert.equal(requests.length,1,'Cancelling a request does not release the renderer before it answers')
  requests[0].resolve({status:200,ok:true,headers:{get:()=>'image/png'},blob:async()=>image()});await flush()
  assert.equal(requests.length,2);assert.equal(JSON.parse(requests[1].options.body).scene,'aol','The backdrop goes before widget art')
  requests[1].resolve({status:429,ok:false,headers:{get:()=>null},json:async()=>null});await flush()
  assert.equal([...timers.values()].at(-1).delay,600,'A busy renderer is retried promptly by the backdrop too')
  assert.equal(requests.length,3);assert.equal(JSON.parse(requests[2].options.body).art,true)
  backdrop.stop();art.stop()
}

{
  const page = fixture(), queue = new PreviewQueue()
  let reads = 0, finishRead
  const store = {load: () => { reads++; return new Promise(resolve => { finishRead = resolve }) }, save: async () => {}}
  const art = new LayoutPreviewFeed({...page.options, store, queue})
  const backdrop = new LayoutPreviewFeed({...page.options, art:false, backdrop:true, queue})
  art.start(); backdrop.start()
  art.update(document, 'large', 'general'); page.tick()
  backdrop.update(document, 'large', 'general'); page.tick()
  await flush()
  assert.equal(JSON.parse(page.requests[0].options.body).art, 'backdrop', 'The backdrop does not wait while widget art checks storage')
  finishRead(null); await page.answer(0)
  assert.equal(JSON.parse(page.requests[1].options.body).art, true)
  page.requests[1].resolve({status:200, ok:true, headers:new Headers({'Content-Type':'image/png','X-Widget-Digest':'first'}), blob:async()=>image()})
  await flush()
  const url = art.currentUrl
  art.update(edited, 'large', 'general')
  assert.equal([...page.timers.values()].at(-1).delay, 50)
  page.tick(); await flush()
  assert.equal(reads, 1, 'Edits use the mounted sheet without reading storage again')
  assert.equal(page.requests[2].options.headers['X-Widget-Digest'], 'first')
  page.requests[2].resolve(new Response(null, {status:204})); await flush()
  assert.equal(art.currentUrl, url)
  assert.equal(page.updates.at(-1).status, 'ready')
  art.stop(); backdrop.stop()
}

// Exercise the real page watchers when changing preview modes and parked authority.
const page=OnroadLayoutPage.setup({mode:'local',projection:false,unauthorized(){}})
Object.assign(page.backdropFeed,{start(){},update(){},stop(){}})
const pageFeed=fixture()
Object.assign(page.artFeed,pageFeed.options,{publish:update=>{Object.assign(page.state.art,update);pageFeed.updates.push(update)}})
page.state.data={editable:true,revision:1,metadata:{profiles:{large:{widgets:{conditional_mode:{}}},compact:{widgets:{conditional_mode:{}}}}}}
page.state.draft=document
pageFeed.tick();await flush();await pageFeed.answer(0)  // The page feed takes its turn in the shared render queue first.
const artUrl=page.state.art.url
assert(artUrl)
page.state.data.editable=false
assert.equal(page.artFeed.active,false);assert.equal(page.state.art.url,null,'Parked authority changes clear artwork')
page.artFeed.stop()
assert.match(LayoutWidgetPreview.template,/data-preview-source="runtime"/)
assert.match(LayoutWidgetPreview.template,/data-preview-source="sketch"/)
assert.doesNotMatch(LayoutWidgetPreview.template,/scene === 'experimental' \? 'E' : 'C'/)
assert.doesNotMatch(LayoutWidgetPreview.template,/M38 78 Q96 107 154 78/)
console.log('Canonical widget art: metadata, races, retained refreshes, profile/mode switches, retries, auth and cleanup passed')

{
  const entries = new Map()
  const store = {load: async key => entries.get(key), save: async (key, value) => { entries.set(key, value) }, remove: async key => { entries.delete(key) }}
  for (const revisit of [false, true]) {
    const page = fixture()
    const feed = new LayoutPreviewFeed({...page.options, store})
    feed.start()
    feed.update(document, 'compact', 'general')
    page.tick()
    for (let i=0; i<20 && !page.requests.length; i++) await new Promise(resolve=>setTimeout(resolve, 5))
    const request = page.requests[0]
    assert.equal(request.options.headers['X-Widget-Digest'], revisit ? 'same-sheet' : undefined)
    if (revisit) assert.deepEqual(page.updates.at(-1).sprites, meta, 'Saved sheet shows before the device answers')
    else assert.equal(page.updates.some(update => update.sprites), false)
    request.resolve(revisit ? new Response(null, {status:204}) :
      new Response(image(), {headers:{'Content-Type':'image/png','X-Widget-Digest':'same-sheet'}}))
    for (let i=0; i<20 && page.updates.at(-1).status !== 'ready'; i++) await new Promise(resolve=>setTimeout(resolve, 5))
    assert.equal(page.updates.at(-1).status, 'ready')
    assert.deepEqual(page.updates.at(-1).sprites, meta)
    for (let i=0; i<20 && !entries.size; i++) await new Promise(resolve=>setTimeout(resolve, 5))
    assert.equal([...entries.values()][0].digest, 'same-sheet')
    feed.stop()
  }
}
{
  const page = fixture()
  const feed = new LayoutPreviewFeed({...page.options, store: {load: async () => ({digest: 'bad', art: null, png: new ArrayBuffer(4)}),
    save: async () => {}, remove: async () => { page.removed = true }}})
  feed.start(); feed.update(document, 'compact', 'general'); page.tick()
  for (let i=0; i<20 && !page.requests.length; i++) await new Promise(resolve=>setTimeout(resolve, 5))
  assert.equal(page.requests[0].options.headers['X-Widget-Digest'], undefined, 'A corrupt saved sheet is dropped, not revalidated')
  assert.equal(page.removed, true)
  feed.stop()
}
console.log('Saved widget sheets: instant revisit, digest revalidation and corrupt-entry cleanup passed')
