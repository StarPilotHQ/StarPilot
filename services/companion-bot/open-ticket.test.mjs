import test from 'node:test';
import assert from 'node:assert/strict';
import {openTicket,openTicketDefinition,openTicketInteraction,ticketPlan} from './open-ticket.mjs';
import {supportForum,supportTags} from './thread-tags.mjs';

const member='111111111111111111', actor='222222222222222222', maintainer='333333333333333333', droid='444444444444444444';
const base={REPORT_MAINTAINER_ID:maintainer,ANDROID_REPORT_MAINTAINER_ID:droid,DISCORD_BOT_TOKEN:'test',STARPORT_FORUM_TAG_ID:'555555555555555555'};

function harness(t,{memberBot=false}={}){
  const calls=[], stored=[];
  const env={...base,REPORTS:{idFromName:v=>v,get:name=>({fetch:async(url,options)=>{
    stored.push({name,url,body:JSON.parse(options?.body||'null')});
    return url.endsWith('/sage-role')?Response.json({id:'6'}):Response.json({ok:true});
  }})}};
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    calls.push({url:String(url),method:options.method||'GET',body:options.body&&JSON.parse(options.body)});
    if(String(url).includes('/members/'))return Response.json({user:{id:member,username:'driver',bot:memberBot}});
    if(String(url).endsWith('/threads'))return Response.json({id:'777777777777777777',parent_id:supportForum,message:{id:'777777777777777777',channel_id:'777777777777777777'}});
    return Response.json({});
  });
  return {env,calls,stored};
}

test('command definition has a member, type and issue',()=>{
  assert.deepEqual(openTicketDefinition.options.filter(o=>o.required).map(o=>o.name),['member','type','issue']);
  assert.ok(openTicketDefinition.description.length<=100);
  for(const option of openTicketDefinition.options)assert.ok(option.description.length<=100);
});

test('plans pick platform, kind and tags for each type',()=>{
  assert.deepEqual(ticketPlan(base,'ios').tags,[supportTags.Open,supportTags.iOS]);
  assert.equal(ticketPlan(base,'android').maintainer,droid);
  assert.deepEqual(ticketPlan(base,'galaxy','android').tags,[supportTags.Open,supportTags.Android,supportTags.Galaxy]);
  const starport=ticketPlan(base,'starport','ios');
  assert.equal(starport.platform,'android');
  assert.equal(starport.reportKind,'starport');
  assert.equal(ticketPlan(base,'controller').reportKind,'controller');
  assert.equal(ticketPlan(base,'driving'),null);
});

test('opens a forum ticket for the member and links staff actions',async t=>{
  const {env,calls,stored}=harness(t);
  const message=await openTicket(env,{member,type:'ios',issue:'CarPlay map stays blank after connecting',actor});
  assert.match(message,/^Opened a ticket for <@111111111111111111> under iPhone app\. \[Open the ticket\]\(https:\/\/discord\.com\/channels\/1387432184121393333\/777777777777777777\)$/);
  const post=calls.find(c=>c.url.endsWith('/channels/'+supportForum+'/threads'));
  assert.match(post.body.name,/^🟠 iOS — CarPlay map stays blank/);
  assert.deepEqual(post.body.applied_tags,[supportTags.Open,supportTags.iOS]);
  assert.deepEqual(post.body.message.allowed_mentions,{parse:[],users:[member,maintainer]});
  assert.ok(JSON.stringify(post.body.message).includes('case:'+member+':ios:menu'));
  const embed=post.body.message.embeds[0];
  assert.equal(post.body.message.content,'<@'+member+'> <@'+maintainer+'>');
  assert.equal(embed.title,'iPhone app support');
  assert.equal(embed.description,'CarPlay map stays blank after connecting');
  assert.deepEqual(embed.fields,[{name:'By',value:'<@'+member+'>',inline:true},{name:'Assigned to',value:'<@'+maintainer+'>',inline:true},{name:'Opened by',value:'<@'+actor+'>',inline:true}]);
  assert.equal(embed.footer,undefined);
  assert.ok(embed.timestamp&&embed.color);
  assert.ok(!JSON.stringify(embed).match(/wiki|donat/i));
  const record=stored.find(s=>s.url.endsWith('/register-referral'));
  assert.equal(record.name,member);
  assert.deepEqual({...record.body,created:0},{id:'777777777777777777',title:record.body.title,platform:'ios',reportKind:'connection',created:0,reporter:'driver'});
  assert.deepEqual(stored.find(s=>s.url.endsWith('/referrals/retype')).body,{channel:'777777777777777777',reporter:member,platform:'ios'});
});

test('refuses bots, missing issues and unknown types',async t=>{
  const {env,calls}=harness(t,{memberBot:true});
  assert.equal(await openTicket(env,{member,type:'ios',issue:'x',actor}),'Choose a person, not a bot.');
  assert.equal(await openTicket(env,{member,type:'ios',issue:'  ',actor}),'Describe the issue.');
  assert.equal(await openTicket(env,{member,type:'driving',issue:'x',actor}),'Choose a report type.');
  assert.ok(!calls.some(c=>c.url.endsWith('/threads')));
});

test('only StarPilot Sage can open tickets',async t=>{
  const {env,calls}=harness(t);
  const pending=[];
  const i={type:2,guild_id:'1387432184121393333',application_id:'1',token:'tok',member:{user:{id:actor},roles:[]},
    data:{type:1,name:'open-ticket',options:[{name:'member',value:member},{name:'type',value:'ios'},{name:'issue',value:'Broken'}]}};
  const response=await openTicketInteraction(i,env,{waitUntil:p=>pending.push(p)});
  assert.deepEqual(await response.json(),{type:5,data:{flags:64}});
  await Promise.all(pending);
  assert.ok(!calls.some(c=>c.url.endsWith('/threads')));
  assert.match(JSON.stringify(calls.at(-1).body),/requires the StarPilot Sage role/);
});
