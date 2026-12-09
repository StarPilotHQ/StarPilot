import test from 'node:test';
import assert from 'node:assert/strict';
import {caseButtons,caseInteraction,caseAction} from './case-actions.mjs';
import {supportForum} from './thread-tags.mjs';

const env={REPORTS:{idFromName:v=>v,get:()=>({fetch:()=>Response.json({id:'6'})})},REPORT_MAINTAINER_ID:'2',ANDROID_REPORT_MAINTAINER_ID:'3',DISCORD_BOT_TOKEN:'test'};
const interaction=(command,actor)=>({type:3,guild_id:'1387432184121393333',member:{user:{id:actor},roles:actor==='3'?['6']:[]},channel_id:'4',data:{custom_id:'case:1:ios:'+command}});

test('reporter can add details and staff get a private action menu',async()=>{
  assert.equal(caseButtons('1','ios')[0].components.length,2);
  assert.equal((await (await caseInteraction(interaction('note','1'),env)).json()).type,9);
  assert.equal((await (await caseInteraction(interaction('menu','1'),env)).json()).data.components[0].components.length,1);
  assert.equal((await (await caseInteraction(interaction('menu','2'),env)).json()).data.components[0].components.length,1);
  const menu=await (await caseInteraction(interaction('menu','3'),env)).json();
  assert.equal(menu.data.flags,32832);
  const picker=menu.data.components[0].components[1].components[0];
  assert.equal(picker.type,3);
  assert.deepEqual(picker.options.slice(0,3).map(o=>o.value),['tags','working','assign']);
  assert.equal(new Set(picker.options.map(o=>o.value)).size,21);
  for(const option of picker.options) assert.ok(option.label && option.emoji.name && option.description.length <= 100 && option.description.length > 0);
  assert.match((await (await caseInteraction(interaction('priority:5','2'),env)).json()).data.components[0].components[0].content,/original/);
});
test('priority is stored on the verified ticket and a repeated interaction posts once',async()=>{
  const data=new Map([['thread:4',{platform:'ios',title:'Original'}]]);
  const storage={get:k=>data.get(k),put:(k,v)=>data.set(k,v),transaction:fn=>fn(storage)};
  const prior=globalThis.fetch;
  const messages=[];
  globalThis.fetch=async(url,options)=>{
    if(options.method==='POST'){messages.push(JSON.parse(options.body));return Response.json({id:'8'});}
    return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:[]});
  };
  try{
    const action={action:'priority',channel:'4',platform:'ios',value:'0',actor:'2',interaction:'9'};
    await caseAction(storage,env,action);
    await caseAction(storage,env,action);
    assert.equal(data.get('thread:4').priority,'0');
    assert.equal(data.get('thread:4').title,'Original');
    assert.equal(messages.length,1);
    assert.deepEqual(messages[0].allowed_mentions.parse,[]);
  }finally{globalThis.fetch=prior;}
});

test('marking in progress preserves topics and assignment uses a Discord user picker',async()=>{
  const pick=interaction('pick:4','3');
  pick.data.values=['assign'];
  const picker=await (await caseInteraction(pick,env)).json();
  assert.equal(picker.data.flags,32832);
  assert.equal(picker.data.components[0].components[1].components[0].type,5);
  const prior=globalThis.fetch, patched=[];
  globalThis.fetch=async(url,options)=>{
    if(options.method==='PATCH'){patched.push(JSON.parse(options.body));return Response.json({});}
    if(options.method==='POST')return Response.json({id:'8'});
    return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:['1565236988913913887','42']});
  };
  const data=new Map([['thread:4',{platform:'ios'}]]);
  const store={get:k=>data.get(k),put:(k,v)=>data.set(k,v),transaction:fn=>fn(store)};
  try{
    await caseAction(store,env,{channel:'4',platform:'ios',action:'working',actor:'3',interaction:'11'});
    assert.deepEqual(patched,[{applied_tags:['42','1565237023265263657']}]);
  }finally{globalThis.fetch=prior;}
});

test('only the reporter can give feedback or mark a request fulfilled',async()=>{
  const open=async(command,actor)=> (await caseInteraction(interaction(command,actor),env)).json();
  assert.equal((await open('feedback:4','1')).type,9);
  assert.equal((await open('feedback:4','2')).data.flags,32832);
  assert.equal((await open('fulfilled:4','3')).data.flags,32832);
  assert.equal((await open('fulfilled:5','1')).data.flags,32832);
});

test('each reporter update puts working staff controls beneath the new card',async t=>{
  const data=new Map([['thread:4',{platform:'ios'}]]);
  const store={get:k=>data.get(k),put:(k,v)=>data.set(k,v),transaction:fn=>fn(store)};
  const posts=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='POST'){posts.push(JSON.parse(options.body));return Response.json({id:'8'});}
    return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:[]});
  });
  for(const action of ['feedback','note']){
    await caseAction(store,env,{channel:'4',platform:'ios',user:'1',actor:'1',action,value:'Still happens',interaction:action});
    const post=posts.at(-1);
    assert.equal(post.flags,32768);
    assert.match(post.components[0].components[0].content,/Still happens/);
    assert.equal(post.components[1].components[1].custom_id,'case:1:ios:menu');
  }
});

test('closing archives after the status card and reopening restores the same thread',async t=>{
  const data=new Map([['thread:4',{platform:'ios'}]]);
  const store={get:k=>data.get(k),put:(k,v)=>data.set(k,v),transaction:fn=>fn(store)};
  const thread={id:'4',type:11,parent_id:supportForum,applied_tags:['42','1565236988913913887'],thread_metadata:{archived:false}};
  const events=[];
  let unfollowStatus=204;
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='DELETE'){
      assert.equal(url,'https://discord.com/api/v10/channels/4/thread-members/3');
      events.push('unfollow closer');
      return new Response(null,{status:unfollowStatus});
    }
    if(options.method==='PATCH'){
      const patch=JSON.parse(options.body);
      if(patch.applied_tags)thread.applied_tags=patch.applied_tags;
      if('archived' in patch)thread.thread_metadata.archived=patch.archived;
      events.push(patch);
    }
    if(options.method==='POST'){
      events.push(JSON.parse(options.body).components[0].accent_color);
      return Response.json({id:'8'});
    }
    return Response.json(thread);
  });
  const act=(action,value,id)=>caseAction(store,env,{channel:'4',user:'1',platform:'ios',actor:'3',action,value,interaction:id});
  await act('status','Closed','1');
  assert.deepEqual(events,[{applied_tags:['42','1565237052524466207']},0x3498db,'unfollow closer',{archived:true}]);
  assert.match((await (await act('working',null,'2')).json()).message,/closed or archived/);
  await act('status','Open','3');
  assert.deepEqual(events.slice(4),[{applied_tags:['42','1565236988913913887'],archived:false},0xe74c3c]);
  unfollowStatus=403;
  assert.match((await (await act('status','Closed','4')).json()).message,/archived.*could not unfollow you/);
  assert.equal(thread.thread_metadata.archived,true);
  await act('status','Open','5');
  events.length=0;
  await caseAction(store,env,{channel:'4',user:'1',platform:'ios',actor:'1',action:'fulfilled',interaction:'6'});
  assert.equal(events.includes('unfollow closer'),false);
  assert.equal(thread.thread_metadata.archived,true);
});

test('the overview is staff-only and reads archived tickets without posting',async t=>{
  const denied=await (await caseInteraction(interaction('overview:4','1'),env)).json();
  assert.match(denied.data.components[0].components[0].content,/Sage/);
  const data=new Map([['thread:4',{platform:'ios',priority:'0',assignee:'3'}],['latest-diagnostics:4','https://discord.com/channels/1/10/20']]);
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    assert.equal(options.method,'GET');
    return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:[],thread_metadata:{archived:true}});
  });
  const summary=await (await caseAction({get:k=>data.get(k)},env,{channel:'4',platform:'ios',action:'overview'})).json();
  assert.match(summary.message,/archived/);
  assert.match(summary.message,/Priority: 0/);
  assert.match(summary.message,/channels\/1\/10\/20/);
});

test('asking a question pings only the reporter and offers feedback',async t=>{
  const data=new Map([['thread:4',{platform:'ios'}]]);
  const storage={get:k=>data.get(k),put:(k,v)=>data.set(k,v),transaction:fn=>fn(storage)};
  let message;
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='POST'){message=JSON.parse(options.body);return Response.json({id:'9'});}
    return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:[]});
  });
  await caseAction(storage,env,{channel:'4',platform:'ios',user:'1',actor:'3',action:'question',interaction:'123',value:'Which build?'});
  assert.deepEqual(message.allowed_mentions,{parse:[],users:['1']});
  assert.match(JSON.stringify(message.components),/Which build/);
  assert.match(JSON.stringify(message.components),/case:1:ios:feedback:4/);
});

test('deployment keeps the commit, testing adds the build, and the forum title follows the ticket lifecycle',async t=>{
  const records=new Map([['thread:4',{platform:'ios'}]]);
  const storage={get:key=>records.get(key),put:(key,val)=>records.set(key,val),transaction:fn=>fn(storage)};
  const thread={id:'4',type:11,parent_id:supportForum,name:'🟠 Sentry preview',applied_tags:[],thread_metadata:{}};
  const posts=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='PATCH')Object.assign(thread,JSON.parse(options.body));
    if(options.method==='POST')posts.push(JSON.parse(options.body));
    return Response.json(thread);
  });
  const run=(action,extra={})=>caseAction(storage,env,{channel:'4',user:'1',actor:'3',platform:'ios',action,interaction:action,...extra});
  const commit='https://github.com/StarPilotHQ/StarPilot/commit/1234abc';
  await run('awaiting',{commit});
  assert.equal(thread.name,'⚪ Sentry preview');
  assert.deepEqual(posts.at(-1).allowed_mentions.users,[]);
  await run('testing',{build:'2.0 (332)',value:'Check the preview.'});
  assert.equal(thread.name,'🟣 Sentry preview');
  assert.deepEqual(posts.at(-1).allowed_mentions.users,['1']);
  assert.ok(JSON.stringify(posts.at(-1)).includes(commit));
  assert.ok(JSON.stringify(posts.at(-1)).includes('2.0 (332)'));
  await run('investigate');
  assert.equal(thread.name,'🔴 Sentry preview');
  await run('fulfilled',{actor:'1'});
  assert.equal(thread.name,'🟢 Sentry preview');
});

test('slash command opens only an ephemeral staff menu without posting to the ticket',async t=>{
  const {privateStaffCommand}=await import('./case-actions.mjs');
  const i={guild_id:'1387432184121393333',channel_id:'4',application_id:'9',token:'fixture',member:{roles:['6']}};
  const edits=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='PATCH'){
      assert.ok(url.endsWith('/messages/@original'));
      edits.push(JSON.parse(options.body));
      return Response.json({});
    }
    assert.equal(options.method,'GET');
    if(url.endsWith('/channels/4'))return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:[]});
    assert.ok(url.endsWith('/channels/4/messages/4'));
    return Response.json({channel_id:'4',author:{id:'9'},components:caseButtons('1','ios')});
  });
  for(const roles of [['6'],[]]){
    i.member.roles=roles;
    let job;
    const deferred=await privateStaffCommand(i,env,{waitUntil:p=>{job=p;}}).json();
    assert.equal(deferred.data.flags,64);
    await job;
    assert.ok(edits.at(-1).flags & 64);
    assert.match(JSON.stringify(edits.at(-1)),roles.length?/case:1:ios:pick:4/:/requires the StarPilot Sage role/);
  }
});

test('a renamed, previously moved ticket opens its private menu even without Discord message history',async t=>{
  const {privateStaffCommand}=await import('./case-actions.mjs');
  const {referralStore}=await import('./referrals.mjs');
  const channel='1574999999999999999',reporter='1574000000000000000';
  const entries=new Map([['report:old',{destination:channel,reporter,platform:'ios',state:'moved'}]]);
  let lists=0;
  const store={get:k=>entries.get(k),put:(k,v)=>entries.set(k,v),list:()=>{lists++;return new Map(entries);}};
  const runtime={REPORTS:{idFromName:k=>k,get:k=>({fetch:(url,init)=>k==='companion-bot-setup'
    ?Response.json({id:'sage'}):referralStore(new URL(url).pathname,new Request(url,init),store,{})})}};
  const i={guild_id:'1387432184121393333',channel_id:channel,channel:{parent_id:supportForum},application_id:'9',token:'fixture',member:{roles:['sage']}};
  t.mock.method(globalThis,'fetch',async(url,o)=>{
    assert.equal(o.method,'PATCH');
    assert.ok(url.endsWith('/messages/@original'));
    const card=JSON.parse(o.body);
    assert.ok(card.flags & 64);
    assert.ok(JSON.stringify(card).includes('case:'+reporter+':ios:'+(i.data?'appTesting':'pick')+':'+channel));
    return Response.json({});
  });
  for(let n=0;n<2;n++){
    if(n===1)i.data={name:'test-app'};
    let done;
    assert.equal((await privateStaffCommand(i,runtime,{waitUntil:p=>{done=p;}}).json()).data.flags,64);
    await done;
  }
  assert.equal(lists,1);
});

test('old webhook tickets use their verified report reference or exact saved thread URL',async t=>{
  const {privateStaffCommand}=await import('./case-actions.mjs');
  const guild='1387432184121393333', channel='1574999999999999999', user='1574000000000000000';
  const ref='C80EA1A0-6ED0-4F9C-880C-E91C83F04049';
  const threadURL='https://discord.com/channels/'+guild+'/'+channel+'/'+channel;
  let readable=true, edits=0;
  const runtime={DISCORD_BOT_TOKEN:'test',REPORTS:{idFromName:k=>k,get:k=>({fetch:async(url,init)=>{
    if(k==='companion-bot-setup')return Response.json({id:'sage'});
    if(k==='driving-referral-review')return new Response(null,{status:404});
    const body=JSON.parse(init.body);
    if(k===user){
      assert.equal(body.reference,ref);
      return Response.json({threadURL});
    }
    assert.equal(k,'dashboard:ios');
    return Response.json(body.cursor?{reports:[{userID:user,platform:'ios',threadURL}],cursor:null}:
      {reports:[{userID:'3',platform:'ios',threadURL:threadURL.replace(channel,'123')}],cursor:'page2'});
  }})}};
  t.mock.method(globalThis,'fetch',async(url,opts)=>{
    if(opts.method==='PATCH'){
      assert.ok(url.endsWith('/messages/@original'));
      const card=JSON.parse(opts.body);
      assert.ok(card.flags & 64);
      assert.ok(JSON.stringify(card).includes('case:'+user+':ios:pick:'+channel));
      edits++;
      return Response.json({});
    }
    assert.equal(opts.method,'GET');
    if(url.endsWith('/channels/'+channel))return Response.json({id:channel,parent_id:supportForum,type:11,applied_tags:[]});
    if(!readable)return new Response(null,{status:403});
    return Response.json({channel_id:channel,author:{id:'2'},content:'Report from <@'+user+'> (Nate)\nReference: '+ref+'\n\nTesting'});
  });
  for(readable of [true,false]){
    let job;
    const ack=await privateStaffCommand({guild_id:guild,channel_id:channel,application_id:'9',member:{roles:['sage']}},runtime,{waitUntil:p=>{job=p;}}).json();
    assert.equal(ack.data.flags,64);
    await job;
  }
  assert.equal(edits,2);
});

test('comma testing adds the official branch instruction only to the comma testing request',async t=>{
  const {galaxyLogSteps,updateComma}=await import('./galaxy-log-request.mjs');
  for(const kind of ['connection','controller','starport']){
    const steps=galaxyLogSteps({kind,platform:'android'});
    assert.ok(steps[0].startsWith(updateComma));
    assert.match(steps.at(-1),/offline.*branch and version/);
  }
  const posts=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='POST'){posts.push(JSON.parse(options.body));return Response.json({id:'8'});}
    return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:[]});
  });
  const records=new Map([['thread:4',{platform:'ios'}]]);
  const store={get:k=>records.get(k),put:(k,v)=>records.set(k,v),transaction:fn=>fn(store)};
  for(const selected of ['testing','commaTesting','appTesting']){
    const pick=interaction('pick:4','3');
    pick.data.values=[selected];
    const modal=(await (await caseInteraction(pick,env)).json()).data;
    assert.equal(modal.custom_id,'case:1:ios:'+selected+':4');
    await caseAction(store,env,{action:'testing',commaTesting:selected==='commaTesting',appTesting:selected==='appTesting',platform:'ios',channel:'4',user:'1',actor:'3',value:'Verify the fix.',build:'2.0 (332)',interaction:selected});
    const sections=posts.at(-1).components.find(c=>c.type===17).components;
    assert.equal(sections[1].type,14);
    assert.equal(sections[2].content,'**Message from <@3>**\nVerify the fix.');
    assert.equal(sections[3].type,14);
    const card=JSON.stringify(posts.at(-1));
    assert.equal(card.includes('https://testflight.apple.com/join/nfUDuEm4'),selected==='appTesting');
    assert.equal(card.includes(updateComma),selected==='commaTesting');
    assert.equal(card.includes('2.0 (332)'),selected!=='appTesting');
  }
});

test('Android beta request links the group and Play opt-in and asks for fresh app logs',async t=>{
  let posted;
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='POST'){posted=options.body;return Response.json({id:'8'});}
    return Response.json({id:'4',type:11,parent_id:supportForum,applied_tags:[]});
  });
  const records=new Map([['thread:4',{platform:'android'}]]);
  const store={get:k=>records.get(k),put:(k,v)=>records.set(k,v),transaction:fn=>fn(store)};
  await caseAction(store,env,{action:'testing',appTesting:true,platform:'android',channel:'4',user:'1',actor:'3',interaction:'android-beta'});
  for(const text of ['groups.google.com/g/galaxy-starpilot-android-beta','play.google.com/apps/testing/com.starpilot.galaxy','Debugging options','fresh app logs','existing ticket'])assert.ok(posted.includes(text));
  assert.doesNotMatch(posted,/TestFlight|build number/i);
});

test('staff can move a report to another type and its controls follow the new platform',async t=>{
  const pick=interaction('pick:4','3');
  pick.data.values=['reportType'];
  const picker=(await (await caseInteraction(pick,env)).json()).data.components[0].components[1].components[0];
  assert.equal(picker.custom_id,'case:1:ios:reportType:4');
  assert.deepEqual(picker.options.map(o=>o.value),['ios','android','galaxy','starport','controller','driving']);
  const bad=interaction('reportType:4','3');
  bad.data.values=['phone'];
  assert.match(JSON.stringify(await (await caseInteraction(bad,env)).json()),/valid value/);

  const url='https://discord.com/channels/1387432184121393333/4/7';
  const data=new Map([['thread:4',{platform:'ios',reportKind:'connection',title:'iOS — Map freezes',reporter:'Sam',created:5}],
    ['reference:ABC',{threadURL:url}],['reference:DEF',{threadURL:'https://discord.com/channels/1387432184121393333/44/7'}]]);
  const store={get:k=>data.get(k),put:(k,v)=>data.set(k,v),delete:k=>data.delete(k),list:({prefix})=>new Map([...data].filter(([k])=>k.startsWith(prefix))),transaction:fn=>fn(store)};
  const calls=[];
  const runtime={...env,STARPORT_FORUM_TAG_ID:'1567000000000000001',REPORTS:{idFromName:v=>v,get:name=>({fetch:async(u,o)=>{calls.push([name,new URL(u).pathname,JSON.parse(o.body)]);return Response.json({ok:true});}})}};
  const patches=[],posts=[];
  t.mock.method(globalThis,'fetch',async(u,o)=>{
    if(o.method==='PATCH'){patches.push([u,JSON.parse(o.body)]);return Response.json({});}
    if(o.method==='POST'){posts.push(JSON.parse(o.body));return Response.json({id:'8'});}
    if(u.endsWith('/messages/4'))return Response.json({author:{id:'9',bot:true},components:caseButtons('1','ios')});
    return Response.json({id:'4',type:11,name:'⚪ iOS — Map freezes',parent_id:supportForum,applied_tags:['1565237023265263657','1567744790856990730','1565237084447445122']});
  });
  const message=await (await caseAction(store,runtime,{channel:'4',platform:'ios',user:'1',actor:'3',action:'reportType',value:'starport',interaction:'12'})).json();
  assert.equal(message.message,'Moved this report to StarPort.');
  assert.deepEqual(patches[0][1],{name:'⚪ StarPort — Map freezes',applied_tags:['1565237023265263657','1565237084447445122','1567000000000000001']});
  assert.deepEqual(data.get('thread:4'),{platform:'android',reportKind:'starport',title:'StarPort — Map freezes',reporter:'Sam',created:5});
  assert.equal(data.get('reference:ABC'),undefined);
  assert.deepEqual(data.get('reference:android:ABC'),{threadURL:url});
  assert.ok(data.get('reference:DEF'));
  assert.deepEqual(calls.map(c=>[c[0],c[1]]),[['dashboard:android','/dashboard-put'],['driving-referral-review','/referrals/retype']]);
  assert.equal(calls[0][2].record.title,'StarPort — Map freezes');
  assert.equal(calls[0][2].record.created,5);
  assert.equal(calls[0][2].record.reporter,'Sam');
  assert.match(JSON.stringify(patches[1][1]),/case:1:android:menu/);
  assert.doesNotMatch(JSON.stringify(patches[1][1]),/case:1:ios:/);
  assert.match(JSON.stringify(posts[0]),/moved this report to \*\*StarPort\*\*/);
  assert.match(JSON.stringify(posts[0]),/case:1:android:menu/);
  assert.deepEqual(posts[0].allowed_mentions.users,[]);

  const again=await (await caseAction(store,runtime,{channel:'4',platform:'ios',user:'1',actor:'3',action:'reportType',value:'galaxy',interaction:'13'})).json();
  assert.match(again.message,/could not be verified/);
});

test('changing to galaxy keeps the platform and a galaxy topic tag survives other moves',async t=>{
  const data=new Map([['thread:4',{platform:'ios',title:'iOS — Car play drops'}]]);
  const store={get:k=>data.get(k),put:(k,v)=>data.set(k,v),delete:k=>data.delete(k),list:()=>new Map(),transaction:fn=>fn(store)};
  let tags=['1565236988913913887','1567744790856990730','1567747425047941200'],name='🟠 iOS — Car play drops';
  const patches=[];
  t.mock.method(globalThis,'fetch',async(u,o)=>{
    if(o.method==='PATCH'){const b=JSON.parse(o.body);patches.push(b);tags=b.applied_tags;name=b.name;return Response.json({});}
    if(o.method==='POST')return Response.json({id:'8'});
    return Response.json({id:'4',type:11,name,parent_id:supportForum,applied_tags:tags});
  });
  const run=(value,n)=>caseAction(store,env,{channel:'4',platform:'ios',user:'1',actor:'2',action:'reportType',value,interaction:n}).then(r=>r.json());
  assert.match((await run('ios','a')).message,/already iPhone app/);
  await run('android','b');
  assert.deepEqual(patches[0],{name:'🟠 Android — Car play drops',applied_tags:['1565236988913913887','1567747425047941200','1567744808926322811']});
  data.set('thread:4',{...data.get('thread:4'),platform:'ios'});
  await run('galaxy','c');
  assert.equal(name,'🟠 Galaxy — Car play drops');
  assert.equal(data.get('thread:4').platform,'ios');
  await run('controller','d');
  assert.equal(name,'🟠 Bluetooth controller — Car play drops');
  assert.deepEqual(tags,['1565236988913913887']);
});

test('choosing driving points staff to StarBot without posting or changing the ticket',async t=>{
  const data=new Map([['thread:4',{platform:'ios',title:'iOS — Brakes hard'}]]);
  const store={get:k=>data.get(k),put:(k,v)=>data.set(k,v),delete:k=>data.delete(k),list:()=>new Map(),transaction:fn=>fn(store)};
  const posts=[],patches=[];
  t.mock.method(globalThis,'fetch',async(u,o)=>{
    if(o.method==='PATCH'){patches.push(o.body);return Response.json({});}
    if(o.method==='POST'){posts.push(JSON.parse(o.body));return Response.json({id:'8'});}
    return Response.json({id:'4',type:11,name:'🟠 iOS — Brakes hard',parent_id:supportForum,applied_tags:[]});
  });
  const r=await (await caseAction(store,env,{channel:'4',platform:'ios',user:'1',actor:'3',action:'reportType',value:'driving',interaction:'d1'})).json();
  assert.match(r.message,/\/review-for-driving/);
  assert.equal(patches.length,0);
  assert.equal(data.get('thread:4').title,'iOS — Brakes hard');
  assert.equal(posts.length,0);
});

test('a rate limited rename still posts the testing request and applies the status',async t=>{
  const records=new Map([['thread:4',{platform:'ios'}]]);
  const storage={get:key=>records.get(key),put:(key,val)=>records.set(key,val),transaction:fn=>fn(storage)};
  const thread={id:'4',type:11,parent_id:supportForum,name:'🟠 Sentry preview',applied_tags:[],thread_metadata:{}};
  const posts=[];
  t.mock.method(console,'warn',()=>{});
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    if(options.method==='PATCH'){
      const body=JSON.parse(options.body);
      if(body.name)return new Response('{}',{status:429});
      Object.assign(thread,body);
    }
    if(options.method==='POST')posts.push(JSON.parse(options.body));
    return Response.json(thread);
  });
  const run=(action,extra={})=>caseAction(storage,env,{channel:'4',user:'1',actor:'3',platform:'ios',action,interaction:action,...extra});
  assert.equal((await (await run('testing',{value:'Check the preview.'})).json()).message,'Updated this report.');
  assert.equal(posts.length,1);
  assert.equal(records.get('thread:4').releaseStage,'Ready for testing');
  assert.equal((await (await run('working')).json()).message,'Updated this report.');
  assert.ok(thread.applied_tags.includes('1565237023265263657'));
  assert.equal(thread.name,'🟠 Sentry preview');
});

test('change report type in a driving thread offers a private move to Companion support',async t=>{
  const {privateStaffCommand}=await import('./case-actions.mjs');
  const channel='1574085782967292087';
  const runtime={REPORTS:{idFromName:k=>k,get:()=>({fetch:async()=>Response.json({id:'sage'})})}};
  const cards=[];
  t.mock.method(globalThis,'fetch',async(url,o)=>{
    assert.equal(o.method,'PATCH');
    cards.push(JSON.parse(o.body));
    return Response.json({});
  });
  for(const name of ['change-report-type','companion-staff-action']){
    const i={guild_id:'1387432184121393333',channel_id:channel,channel:{parent_id:'1574085782967292000'},application_id:'9',token:'fixture',member:{roles:['sage']},data:{name}};
    let done;
    await privateStaffCommand(i,runtime,{waitUntil:p=>{done=p;}});
    await done;
  }
  const picker=JSON.stringify(cards[0]);
  assert.ok(cards[0].flags & 64);
  assert.ok(picker.includes('refer:type:'+channel));
  assert.ok(picker.includes('"value":"starport"'));
  assert.ok(!picker.includes('"value":"driving"'));
  assert.match(JSON.stringify(cards[1]),/Could not find a saved Companion report/);
});
