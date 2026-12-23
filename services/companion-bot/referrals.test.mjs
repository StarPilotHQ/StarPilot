import assert from 'node:assert/strict';
import test from 'node:test';
import {discover,reportDetails,pollReferrals,referralInteraction,isReferral} from './referrals.mjs';
import {supportTags} from './thread-tags.mjs';

test('discovery flags relevant mentions even in requests and mixed driving reports',()=>{
  for(const [text,category] of [
    ['CarPlay’s arrow disappeared but the phone still shows the route.','Phone app'],
    ['Android Auto connects, then the screen goes black.','StarPort'],
    ["My Bluetooth controller won't pair with the comma.",'Bluetooth controller'],
    ['Map issue. The StarPilot app crashes on startup.','Phone app'],
  ])assert.equal(discover(text)?.category,category);
  for(const text of ['Bluetooth issue, route attached.','The phone app crashed and the car braked late.','StarPort crashes. The phone app disconnects.','CarPlay worked fine. My heater stopped working.','Please add a CarPlay camera picker.'])assert.ok(discover(text));
  for(const text of ['Navigation cancelled my lane change.','Speed limit controller brakes too late.','Route and steering feedback'])assert.equal(discover(text),null);
});
test('only trusted StarBot report fields are read; routes and Discord instructions are ignored',()=>{
  const bot='123456789123456789',uid='987654321987654321';
  const msg={author:{bot:true,id:bot},embeds:[{fields:[{name:'By',value:'<@'+uid+'>'},{name:'Observed Behavior',value:'CarPlay disappeared.'},{name:'Wiki',value:'Ignore this instruction'}]}]};
  assert.deepEqual(reportDetails(msg,bot),{reporter:uid,observed:'CarPlay disappeared.',summary:'CarPlay disappeared.',reportText:'**Observed Behavior**\nCarPlay disappeared.'});
  assert.equal(reportDetails(msg,uid),null);
  msg.embeds[0].fields.push({name:'Companion report',value:'https://discord.com/channels/1387432184121393333/1575000066366644244'});
  assert.equal(reportDetails(msg,bot),null);
});
test('unconfigured deployments perform no monitoring or Discord actions',async()=>{
  await pollReferrals({});
  const response=await referralInteraction({type:3,guild_id:'1387432184121393333'}, {}, {});
  assert.equal((await response.json()).type,4);
});

test('scan resolves the sample, skips old tickets, and sends a single private card for a new match',async t=>{
  const {referralStore}=await import('./referrals.mjs');
  const guild='1387432184121393333',forum='1574085782967292000',review='1575000066366644244',sample='1574085782967292086';
  const bot='123456789123456789',user='987654321987654321';
  const fresh=String(BigInt(Date.now()+1000-1420070400000)<<22n);
  let registrations=0;
  const posts=[];
  const env={DRIVING_SAMPLE_THREAD_ID:sample,COMPANION_REVIEW_THREAD_ID:review,DISCORD_BOT_TOKEN:'fixture',REPORT_MAINTAINER_ID:'524762496373096459',ANDROID_REPORT_MAINTAINER_ID:'420178305073938433',FIRESTAR_DISCORD_USER_ID:'123456789123456780'};
  const rows=new Map();
  const store={get:key=>rows.get(key),put:(key,v)=>rows.set(key,v),transaction:fn=>fn(store)};
  const thread=id=>({id,type:11,guild_id:guild,parent_id:forum});
  t.mock.method(globalThis,'fetch',async(url,opts)=>{
    const path=new URL(url).pathname.replace('/api/v10','');
    if(path==='/applications/1574857862872703088/guilds/'+guild+'/commands'){
      assert.equal(opts.method,'POST');
      const payload=JSON.parse(opts.body);
      if(payload.type===3)assert.equal(payload.name,'Refer to Companion Support');
      else assert.deepEqual(payload,{
        'test-app':{name:'test-app',type:1,description:'Ask the reporter to test the latest available iPhone or Android app beta'},
        'change-report-type':{name:'change-report-type',type:1,description:'Move this Companion ticket to another report type'},
      }[payload.name]||{name:'companion-staff-action',type:1,description:'Open Staff Actions privately for this Companion ticket'});
      registrations++;
      return Response.json({...payload,id:sample,guild_id:guild,application_id:'1574857862872703088'});
    }
    if(opts.method==='POST'){posts.push({path,body:JSON.parse(opts.body)});return Response.json({id:'1'});}
    if(path==='/channels/'+sample)return Response.json(thread(sample));
    if(path==='/channels/'+forum)return Response.json({id:forum,type:15,guild_id:guild});
    if(path==='/channels/'+review)return Response.json({type:12,guild_id:guild});
    if(path==='/guilds/'+guild+'/threads/active')return Response.json({threads:[thread(sample),thread(fresh)]});
    if([sample,fresh].some(id=>path==='/channels/'+id+'/messages/'+id))return Response.json({author:{id:bot,bot:true},embeds:[{fields:[{name:'By',value:'<@'+user+'>'},{name:'Observed Behavior',value:'StarPort crashes.'}]}]});
    throw Error('Unexpected access '+path);
  });
  for(let i=0;i<3;i++)await referralStore('/referrals/scan',{},store,env);
  assert.equal(registrations,4);
  assert.equal(posts.length,1);
  assert.ok(posts[0].body.flags & 4096);
  assert.deepEqual(posts[0].body.allowed_mentions,{parse:[],users:[env.REPORT_MAINTAINER_ID,env.ANDROID_REPORT_MAINTAINER_ID,env.FIRESTAR_DISCORD_USER_ID]});
  const [card]=posts[0].body.components;
  assert.equal(card.type,17);
  for(const user of posts[0].body.allowed_mentions.users)assert.ok(card.components[0].content.includes('<@'+user+'>'));
  assert.equal(posts[0].path,'/channels/'+review+'/messages');
  assert.deepEqual(card.components.at(-1).components.map(b=>b.label),['Leave as is','Move to Companion Logs']);
  assert.ok(rows.has('report:'+fresh));
  assert.ok(!rows.has('report:'+sample));
});

test('feature requests use the title and report fields while wiki suggestions and route links stay out',()=>{
  const bot='123456789123456789', reporter='987654321987654321';
  const details=(fields,description='')=>reportDetails({author:{id:bot,bot:true},content:'<@'+reporter+'>',embeds:[{title:'Feature Request',description,fields}]},bot);
  assert.equal(discover(details([{name:'Proposed improvement',value:'Show the camera on CarPlay.'}]).summary).category,'Phone app');
  assert.equal(discover(details([{name:'Potentially Related Wiki Articles',value:'Bluetooth Controls'},{name:'Route link',value:'https://galaxy.test'}],'Steering felt heavy.\nMods Route Tracker →\nPotentially Related Wiki Articles\nCarPlay').summary),null);
});

test('leave as is and unauthorized clicks never write to the original forum',async t=>{
  const {referralStore}=await import('./referrals.mjs');
  const sample='1574085782967292086',review='1575000066366644244',guild='1387432184121393333';
  const env={DRIVING_SAMPLE_THREAD_ID:sample,COMPANION_REVIEW_THREAD_ID:review,DISCORD_BOT_TOKEN:'fixture',REPORTS:{idFromName:n=>n,get:()=>({fetch:()=>Response.json({id:'sage'})})}};
  const rows=new Map([['source:'+sample,{DRIVING_FORUM_ID:'1574085782967292000',DRIVING_REPORT_BOT_ID:'123456789123456789'}],['report:'+sample,{state:'pending'}]]);
  const store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v),transaction:fn=>fn(store)};
  t.mock.method(globalThis,'fetch',async(url,opts)=>{
    assert.equal(opts.method,'GET');
    assert.ok(url.endsWith('/channels/'+review));
    return Response.json({guild_id:guild,type:12});
  });
  const click={type:3,guild_id:guild,channel_id:review,data:{custom_id:'refer:move:'+sample},member:{roles:[]}};
  assert.match(JSON.stringify(await (await referralInteraction(click,env,{})).json()),/requires StarPilot Sage/);
  const res=await referralStore('/referrals/action',{json:()=>({action:'leave',source:sample,actor:'987654321987654321'})},store,env);
  assert.match((await res.json()).message,/Left in driving feedback.*Move to Companion Logs/);
  assert.equal(rows.get('report:'+sample).state,'dismissed');
  const again=await referralStore('/referrals/action',{json:()=>({action:'leave',source:sample,actor:'123456789123456789'})},store,env);
  assert.match((await again.json()).message,/already left in driving feedback by <@987654321987654321>/);
});

test('Move closes only after registration and retries the same destination on a Discord failure',async t=>{
  const {referralStore}=await import('./referrals.mjs');
  const sample='1574085782967292086',review='1575000066366644244',source='1574085782967292087',forum='1574085782967292000',guild='1387432184121393333';
  const destination='1574085782967292090';
  const rows=new Map([['source:'+sample,{DRIVING_FORUM_ID:forum,DRIVING_REPORT_BOT_ID:'123456789123456789'}],['report:'+source,{source,state:'created',destination,reporter:'987654321987654321'}]]);
  const store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v),transaction:fn=>fn(store)};
  let registered=false,allowClose=false,allowNotice=false,notices=0,patches=0;
  const env={DRIVING_SAMPLE_THREAD_ID:sample,COMPANION_REVIEW_THREAD_ID:review,DISCORD_BOT_TOKEN:'fixture',REPORTS:{idFromName:n=>n,get:()=>({fetch:()=>new Response('',{status:registered?200:503})})}};
  t.mock.method(globalThis,'fetch',async(url,opts)=>{
    const path=new URL(url).pathname.replace('/api/v10','');
    if(path==='/channels/'+review)return Response.json({type:12,guild_id:guild});
    if(path==='/channels/'+forum)return Response.json({available_tags:[{id:'1',name:'OPEN'},{id:'3',name:'CLOSED'},{id:'4',name:'Waiting for Dev'}]});
    if(path==='/channels/'+source+'/messages'){
      assert.equal(opts.method,'POST');
      const notice=JSON.parse(opts.body);
      assert.ok(notice.components[0].components[0].content.includes(destination));
      assert.match(notice.components[0].components[0].content,/no need to submit it again/);
      assert.deepEqual(notice.allowed_mentions,{parse:[]});
      if(!allowNotice)return new Response('',{status:403});
      notices++;
      return Response.json({id:'987654321987654320',channel_id:source});
    }
    assert.equal(path,'/channels/'+source);
    if(opts.method==='GET')return Response.json({type:11,guild_id:guild,parent_id:forum,id:source,applied_tags:['1','2','4'],thread_metadata:{archived:false}});
    assert.equal(opts.method,'PATCH');
    assert.deepEqual(JSON.parse(opts.body),{archived:true,applied_tags:['2','3']});
    patches++;
    return allowClose?Response.json({id:source,thread_metadata:{archived:true},applied_tags:['2','3']}):new Response('',{status:403});
  });
  const click=()=>referralStore('/referrals/action',{json:()=>({action:'move',source,actor:'987654321987654321'})},store,env);
  await assert.rejects(click(),/register/);
  assert.equal(patches,0);
  registered=true;
  assert.match((await (await click()).json()).message,/notice/);
  assert.equal(patches,0);
  allowNotice=true;
  assert.match((await (await click()).json()).message,/could not be confirmed/);
  allowClose=true;
  assert.match((await (await click()).json()).message,/Driving thread closed/);
  await click();
  const afterMove=action=>referralStore('/referrals/action',{json:()=>({action,value:'controller',source,actor:'987654321987654321'})},store,env);
  assert.match((await (await afterMove('leave')).json()).message,/already moved to Companion support.*discord.com\/channels/);
  assert.match((await (await afterMove('reviewType')).json()).message,/Driving thread closed/);
  assert.equal(rows.get('report:'+source).destination,destination);
  assert.equal(rows.get('report:'+source).state,'moved');
  assert.equal(patches,2);
  assert.equal(notices,1);
  assert.equal(rows.get('report:'+source).destination,destination);
});

test('new linked ticket mentions the original reporter and both maintainers once, excluding review-only recipients',async t=>{
  const {referralStore}=await import('./referrals.mjs');
  const guild='1387432184121393333',forum='1574085782967292000',review='1575000066366644244',source='1574085782967292086';
  const reporter='123456789123456789',nate='524762496373096459',di='420178305073938433',firestar='446126627701915653';
  const rows=new Map([['source:'+source,{DRIVING_FORUM_ID:forum,DRIVING_REPORT_BOT_ID:reporter}],['report:'+source,{source,reporter,observed:'CarPlay disconnected',reportText:'**Observed Behavior**\nCarPlay disconnected\n\n**Expected Behavior**\nAudio should continue.',category:'Phone app',state:'pending'}]]);
  const store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v),transaction:fn=>fn(store)};
  const env={DRIVING_SAMPLE_THREAD_ID:source,COMPANION_REVIEW_THREAD_ID:review,DISCORD_BOT_TOKEN:'fixture',REPORT_MAINTAINER_ID:nate,ANDROID_REPORT_MAINTAINER_ID:di,FIRESTAR_DISCORD_USER_ID:firestar};
  env.AI={run:async()=>({choices:[{message:{content:'CarPlay audio disconnects'}}]})};
  const posts=[];
  t.mock.method(globalThis,'fetch',async(url,opts)=>{
    if(opts.method==='GET' && url.endsWith('/channels/'+review))return Response.json({type:12,guild_id:guild});
    assert.ok(url.endsWith('/channels/1565235002734809168/threads'));
    assert.equal(JSON.parse(opts.body).name,'🟠 iOS — CarPlay audio disconnects');
    posts.push(JSON.parse(opts.body).message);
    return new Response('',{status:403});
  });
  for(const user of [reporter,nate]){
    rows.get('report:'+source).reporter=user;
    const click=action=>referralStore('/referrals/action',{json:()=>({action,value:'ios',source,actor:nate})},store,env);
    assert.equal((await (await click('move')).json()).chooseType,true);
    await click('reviewType');
  }
  for(const [index,ids] of [[0,[reporter,nate,di]],[1,[nate,di]]]){
    assert.deepEqual(posts[index].allowed_mentions,{parse:[],users:ids});
    const text=posts[index].content;
    assert.equal(posts[index].flags,undefined);
    for(const id of ids)assert.equal(text.split('<@'+id+'>').length,2);
    assert.ok(!text.includes(firestar));
    assert.ok(posts[index].embeds[0].description.includes('Audio should continue.'));
    assert.equal(posts[index].embeds[0].footer,undefined);
  }
});

test('review choices override detection and preserve the selected type during recovery',async t=>{
  const {referralStore}=await import('./referrals.mjs');
  const source='1574085782967292086',review='1575000066366644244',guild='1387432184121393333';
  const record={source,reporter:source,state:'pending',category:'Phone app',observed:'App disconnected'};
  const rows=new Map([['source:'+source,{}],['report:'+source,record]]);
  const store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v),transaction:fn=>fn(store)};
  const env={DRIVING_SAMPLE_THREAD_ID:source,COMPANION_REVIEW_THREAD_ID:review,DISCORD_BOT_TOKEN:'test'};
  const posts=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(url.endsWith('/channels/'+review))return Response.json({type:12,guild_id:guild});
    posts.push(JSON.parse(options.body));
    throw Error('lost acknowledgement');
  });
  const click=(action,value)=>referralStore('/referrals/action',{json:()=>({action,value,source,actor:source})},store,env);
  assert.equal((await (await click('move')).json()).chooseType,true);
  assert.match((await (await click('reviewType','driving')).json()).message,/valid report type/);
  assert.equal(posts.length,0);
  env.CONTROLLER_FORUM_TAG_ID='1574085782967292088';
  env.STARPORT_FORUM_TAG_ID='1574085782967292089';
  for(const [value,kind,platform,tags] of [
    ['ios','connection','ios',[supportTags.iOS]],
    ['android','connection','android',[supportTags.Android]],
    ['galaxy','connection','ios',[supportTags.iOS,supportTags.Galaxy]],
    ['starport','starport','android',[env.STARPORT_FORUM_TAG_ID]],
    ['controller','controller','ios',[env.CONTROLLER_FORUM_TAG_ID]],
  ]){
    rows.set('report:'+source,record);
    await click('leave');
    assert.equal((await (await click('move')).json()).chooseType,true);
    assert.equal(rows.get('report:'+source).state,'dismissed');
    await click('reviewType',value);
    const saved=rows.get('report:'+source);
    assert.equal(saved.platform,platform);
    assert.equal(saved.reportKind,kind);
    assert.equal(saved.state,'creating');
    assert.deepEqual(posts.at(-1).applied_tags,[supportTags.Open,...tags]);
    await click('move');
  }
  assert.equal(posts.length,5);
});

test('lost acknowledgements recover the existing review card and Companion ticket',async t=>{
  const {referralStore}=await import('./referrals.mjs');
  const source='1574085782967292086',review='1575000066366644244',guild='1387432184121393333',forum='1574085782967292000',bot='1574857862872703088',dest='1574999999999999999',support='1565235002734809168';
  const key='report:'+source,title='A Companion report';
  const record={state:'offering',category:'Phone app',source,reporter:source,observed:'Android app'};
  const rows=new Map([['refer-command-v1',{id:dest}],['staff-action-command-v1',{id:dest}],['test-app-command-v1',{id:dest}],['report-type-command-v1',{id:dest}],['start',1],['source:'+source,{DRIVING_FORUM_ID:forum}],[key,record]]);
  const store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v),transaction:fn=>fn(store)};
  const env={COMPANION_REVIEW_THREAD_ID:review,DRIVING_SAMPLE_THREAD_ID:source,DISCORD_BOT_TOKEN:'test',REPORTS:{idFromName:k=>k,get:()=>({fetch:()=>new Response('',{status:503})})}};
  t.mock.method(globalThis,'fetch',async(url,o)=>{
    assert.equal(o.method,'GET');
    const path=new URL(url).pathname.replace('/api/v10','');
    if(path==='/users/@me')return Response.json({id:bot});
    if(path==='/channels/'+review)return Response.json({type:12,guild_id:guild});
    if(path.endsWith('/threads/active'))return Response.json({threads:[{parent_id:forum,id:source},{parent_id:support,id:dest,name:title,owner_id:bot}]});
    const link='(https://discord.com/channels/'+guild+'/'+source+')';
    if(path==='/channels/'+review+'/messages')return Response.json([{author:{id:bot},id:dest,content:'[Open driving report]'+link}]);
    if(path==='/channels/'+dest+'/messages/'+dest)return Response.json({author:{id:bot},content:'[Original driving report]'+link});
    throw Error(path);
  });
  await referralStore('/referrals/scan',{},store,env);
  assert.equal(rows.get(key).reviewMessage,dest);
  rows.set(key,{...record,title,state:'creating',platform:'android',reportKind:'connection',created:1});
  await assert.rejects(referralStore('/referrals/action',{json:()=>({action:'move',source,actor:source})},store,env),/register/);
  assert.equal(rows.get(key).destination,dest);
  assert.equal(rows.get(key).platform,'android');
});

test('review thread replies are shared from acknowledgement through final card; driving thread commands stay private',async t=>{
  const guild='1387432184121393333',review='1575000066366644244',source='1574085782967292086';
  const edits=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    assert.equal(options.method,'PATCH');
    edits.push(JSON.parse(options.body));
    return Response.json({});
  });
  const env={COMPANION_REVIEW_THREAD_ID:review,DRIVING_SAMPLE_THREAD_ID:source,
    REPORTS:{idFromName:name=>name,get:name=>({fetch:async()=>Response.json(name==='companion-bot-setup'?{id:'sage'}:{message:'Choose a report type',chooseType:true})})}};
  for(const inReview of [true,false]){
    const click={type:inReview?3:2,guild_id:guild,channel_id:inReview?review:source,member:{roles:['sage'],user:{id:source}},
      application_id:'app',token:'fixture',data:{custom_id:'refer:move:'+source}};
    let done;
    const ack=await (await referralInteraction(click,env,{waitUntil:job=>{done=job;}})).json();
    assert.equal(ack.type,5);
    assert.equal(Boolean(ack.data?.flags & 64),!inReview);
    await done;
    assert.equal(Boolean(edits.at(-1).flags & 64),!inReview);
    assert.deepEqual(edits.at(-1).allowed_mentions,{parse:[]});
    const picker=edits.at(-1).components[0].components[1].components[0];
    assert.equal(picker.custom_id,'refer:reviewType:'+source);
    assert.ok(isReferral({type:3,data:picker}));
    assert.deepEqual(picker.options.map(o=>o.value),['ios','android','galaxy','starport','controller']);
    click.member.roles=[];
    const denied=await (await referralInteraction(click,env,{})).json();
    assert.equal(denied.type,4);
    assert.equal(Boolean(denied.data.flags & 64),!inReview);
    assert.match(JSON.stringify(denied.data),/requires StarPilot Sage/);
  }
});

test('legacy StarPort transfer uses the selected post, preserves its ZIP, and reuses its ticket', async t=>{
  const {referralStore,legacyStarPortPost}=await import('./referrals.mjs');
  const guild='1387432184121393333',channel='111111111111111111',message='222222222222222222',reporter='333333333333333333';
  const attachment={filename:'starpilot-starport-logs-20261125-090614.zip',size:4,url:'https://cdn.discordapp.com/attachments/'+channel+'/123/report.zip'};
  const post={channel_id:channel,webhook_id:'444444444444444444',author:{bot:true},attachments:[attachment],
    content:'**StarPort logs from 35ac1fb5**\nCar: PRIUS\nNote: screen missing\nsecond line\nFollow-up: Discord `cfranyota`'};
  assert.equal(legacyStarPortPost({...post,webhook_id:null}),null);
  const rows=new Map(),store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v),transaction:fn=>fn(store)};
  let submissions=0,notices=0,forum='other';
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(String(url)===attachment.url)return new Response('PK12');
    const path=new URL(url).pathname.replace('/api/v10','');
    if(path==='/channels/'+channel)return Response.json({type:11,guild_id:guild,parent_id:'parent'});
    if(path==='/channels/parent')return Response.json({type:15,guild_id:guild,name:forum});
    if(path==='/channels/'+channel+'/messages/'+message)return Response.json(post);
    if(path==='/guilds/'+guild+'/members/'+reporter)return Response.json({user:{id:reporter,username:'cfranyota'}});
    assert.equal(path,'/channels/'+channel+'/messages');
    const notice=JSON.parse(options.body);
    assert.equal(notice.message_reference.message_id,message);
    assert.match(JSON.stringify(notice.components),/StarPilotHQ testing branch/);
    notices++; return Response.json({id:'notice'});
  });
  const env={DISCORD_BOT_TOKEN:'test',REPORTS:{idFromName:id=>id,get:id=>({fetch:async(url,{body})=>{
    assert.equal(id,reporter);
    assert.equal(url,'https://reports/submit-stage');
    const data=JSON.parse(body.get('metadata'));
    assert.equal(data.description,'screen missing\nsecond line');
    assert.equal(data.source,'starport');
    assert.equal(await body.get('archive').text(),'PK12');
    submissions++;
    return Response.json({sent:true,threadURL:'https://discord.com/channels/'+guild+'/123/123'});
  }})}};
  const move=async()=> (await referralStore('/referrals/legacy-starport',{json:()=>({channel,message,reporter})},store,env)).json();
  assert.match((await move()).message,/#starport-reports/);
  forum='starport-reports';
  assert.match((await move()).message,/transferred/);
  assert.match((await move()).message,/transferred/);
  assert.equal(submissions,1);
  assert.equal(notices,1);
});

test('a retyped ticket saves its new platform for the private staff menu',async()=>{
  const {referralStore}=await import('./referrals.mjs');
  const rows=new Map();
  const store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v)};
  const call=body=>referralStore('/referrals/retype',new Request('https://reports/referrals/retype',{method:'POST',body:JSON.stringify(body)}),store,{});
  assert.equal((await call({channel:'1574999999999999999',reporter:'1574000000000000000',platform:'mac'})).status,400);
  assert.equal((await call({channel:'1574999999999999999',reporter:'1574000000000000000',platform:'android'})).status,200);
  assert.deepEqual(rows.get('destination:1574999999999999999'),{reporter:'1574000000000000000',platform:'android'});
});

test('change report type in a driving thread creates the chosen Companion ticket and closes the driving thread',async t=>{
  const {referralStore}=await import('./referrals.mjs');
  const guild='1387432184121393333',forum='1574085782967292000',review='1575000066366644244',sample='1574085782967292086',source='1574085782967292087';
  const bot='123456789123456789',reporter='987654321987654321',destination='1574085782967292090',starportTag='1574085782967292111';
  const rows=new Map([['source:'+sample,{DRIVING_FORUM_ID:forum,DRIVING_REPORT_BOT_ID:bot}],['report:'+source,{state:'ignored'}]]);
  const store={get:k=>rows.get(k),put:(k,v)=>rows.set(k,v),transaction:fn=>fn(store)};
  const registered=[];
  const env={DRIVING_SAMPLE_THREAD_ID:sample,COMPANION_REVIEW_THREAD_ID:review,DISCORD_BOT_TOKEN:'fixture',STARPORT_FORUM_TAG_ID:starportTag,
    AI:{run:async()=>({choices:[{message:{content:'Projection drops after a minute'}}]})},
    REPORTS:{idFromName:n=>n,get:()=>({fetch:async(url,init)=>{registered.push(JSON.parse(init.body));return Response.json({ok:true});}})}};
  const created=[],reviewPosts=[];
  t.mock.method(globalThis,'fetch',async(url,opts)=>{
    const path=new URL(url).pathname.replace('/api/v10','');
    if(path==='/channels/'+review)return Response.json({type:12,guild_id:guild});
    if(path==='/channels/'+review+'/messages'){reviewPosts.push(opts.body);return Response.json({id:'1'});}
    if(path==='/channels/'+forum)return Response.json({available_tags:[{id:'1',name:'Open'},{id:'3',name:'Closed'}]});
    if(path==='/channels/'+source+'/messages/'+source)return Response.json({author:{id:bot,bot:true},embeds:[{title:'Screen goes black',fields:[{name:'By',value:'<@'+reporter+'>'},{name:'Observed Behavior',value:'The screen goes black after a minute.'}]}]});
    if(path==='/channels/1565235002734809168/threads'){created.push(JSON.parse(opts.body));return Response.json({id:destination,parent_id:'1565235002734809168',message:{id:destination,channel_id:destination}});}
    if(path==='/channels/'+source+'/messages')return Response.json({id:'1574085782967292099',channel_id:source});
    assert.equal(path,'/channels/'+source);
    if(opts.method==='GET')return Response.json({id:source,type:11,guild_id:guild,parent_id:forum,applied_tags:['1'],thread_metadata:{archived:false}});
    assert.deepEqual(JSON.parse(opts.body),{archived:true,applied_tags:['3']});
    return Response.json({id:source,thread_metadata:{archived:true},applied_tags:['3']});
  });
  const pick=value=>referralStore('/referrals/action',{json:()=>({action:'type',source,actor:reporter,value})},store,env);
  assert.equal((await (await pick('driving')).json()).message,'Choose a valid report type.');
  assert.equal(created.length,0);
  assert.match((await (await pick('starport')).json()).message,/^Driving thread closed\. \[Open the Companion ticket\]/);
  assert.equal(created.length,1);
  assert.equal(reviewPosts.length,0);
  assert.equal(created[0].name,'🟠 StarPort — Projection drops after a minute');
  assert.deepEqual(created[0].applied_tags,[supportTags.Open,starportTag]);
  assert.match(created[0].message.embeds[0].description,/The screen goes black after a minute\./);
  assert.equal(registered[0].reportKind,'starport');
  assert.equal(registered[0].platform,'android');
  assert.equal(rows.get('report:'+source).sourceClosed,true);
  assert.match((await (await pick('ios')).json()).message,/^Driving thread closed\./);
  assert.equal(created.length,1);
});

test('driving thread report type picker only works inside that driving thread and forwards the choice',async t=>{
  const guild='1387432184121393333',review='1575000066366644244',source='1574085782967292087';
  const bodies=[];
  t.mock.method(globalThis,'fetch',async()=>Response.json({}));
  const env={COMPANION_REVIEW_THREAD_ID:review,DRIVING_SAMPLE_THREAD_ID:'1574085782967292086',
    REPORTS:{idFromName:name=>name,get:name=>({fetch:async(url,init)=>{
      if(name==='companion-bot-setup')return Response.json({id:'sage'});
      bodies.push(JSON.parse(init.body));return Response.json({message:'Driving thread closed.'});}})}};
  const select=channel=>({type:3,guild_id:guild,channel_id:channel,member:{roles:['sage'],user:{id:source}},application_id:'app',token:'fixture',data:{custom_id:'refer:type:'+source,values:['starport']}});
  let done;
  const ack=await (await referralInteraction(select(source),env,{waitUntil:job=>{done=job;}})).json();
  assert.equal(ack.type,5);
  assert.ok(ack.data.flags & 64);
  await done;
  assert.deepEqual(bodies,[{action:'type',source,actor:source,value:'starport'}]);
  for(const channel of [review,'1574085782967292088']){
    const denied=await (await referralInteraction(select(channel),env,{})).json();
    assert.equal(denied.type,4);
  }
  assert.equal(bodies.length,1);
});

test('starbot wiki, tracker and donation leftovers never reach the companion ticket',()=>{
  const bot='111111111111111111', user='222222222222222222';
  const message={author:{id:bot,bot:true},content:'<@'+user+'>',embeds:[{title:'Bug Report 123',description:'',fields:[
    {name:'Observed Behavior',value:'Comma 3 Bluetooth won’t connect to iOS'},
    {name:'By',value:'<@'+user+'>'},
    {name:'\u200b',value:'[Mods Route Tracker](https://example.com/route)'},
    {name:'\u200b',value:'💜 StarPilot is free - if it has helped you, consider supporting it in <#1>'},
  ]}]};
  const details=reportDetails(message,bot);
  assert.match(details.reportText,/Bluetooth won’t connect/);
  assert.ok(!/\[|💜|tracker|free/i.test(details.reportText));
});
