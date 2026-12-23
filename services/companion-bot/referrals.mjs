import {issueSummary} from './issue-summary.mjs';
import {botPost,ticketTitle,ticketStates,messageText,privateCard,supportCard,ticketEmbed} from './bot-delivery.mjs';
import {caseButtons,companionTypePicker} from './case-actions.mjs';
import {openTicketDefinition} from './open-ticket.mjs';
import {discordTags,galaxyReportTags,supportForum,supportTags} from './thread-tags.mjs';

const guild='1387432184121393333';
const command='Refer to Companion Support';
const object=env=>env.REPORTS.get(env.REPORTS.idFromName('driving-referral-review'));
const rules=[
  ['StarPort',/\b(?:star[ -]?port|android[ -]?auto)\b/i],
  ['Bluetooth controller',/\b(?:(?:bluetooth|bt|usb|wireless|game)[ -]?controllers?|gamepads?|dualsense|joy[ -]?cons?)\b/i],
  ['Phone app',/\b(?:car[ -]?play|galaxy|companion|apps?|phones?|iphones?|android|ios|bluetooth|bt|wi[ -]?fi|hotspots?|mdns|bonjour|sentry|tunnel)\b/i],
];
export function discover(summary){
  for(const [category,pattern] of rules){
    for(const line of summary.split('\n')){
      const index=line.search(pattern);
      if(index>=0)return {category,evidence:line.slice(Math.max(0,index-140),index+300).trim()};
    }
  }
  return null;
}

const id=value=>/^\d{17,20}$/.test(value||'');
const configured=env=>id(env.COMPANION_REVIEW_THREAD_ID) && id(env.DRIVING_SAMPLE_THREAD_ID);
async function resolveSource(store,env){
  const key='source:'+env.DRIVING_SAMPLE_THREAD_ID;
  let source=await store.get(key);
  if(!source){
    const path='/channels/'+env.DRIVING_SAMPLE_THREAD_ID;
    const thread=await discordTags(env,path);
    if(thread.guild_id!==guild || thread.type!==11 || !id(thread.parent_id) || thread.parent_id===supportForum)throw Error('Driving sample is outside the expected forum');
    const parent=await discordTags(env,'/channels/'+thread.parent_id);
    const msg=await discordTags(env,path+'/messages/'+thread.id);
    if(parent.type!==15 || parent.guild_id!==guild || !id(msg.author?.id) || !reportDetails(msg,msg.author.id))throw Error('Driving sample report fields unavailable');
    source={DRIVING_FORUM_ID:parent.id,DRIVING_REPORT_BOT_ID:msg.author.id};
    await store.put(key,source);
  }
  return {...env,...source};
}
async function staffDestination(env){
  const t=await discordTags(env,'/channels/'+env.COMPANION_REVIEW_THREAD_ID);
  if(t.guild_id!==guild || t.thread_metadata?.archived || t.thread_metadata?.locked)throw Error('Review thread unavailable');
  if(t.type===12)return;
  if(t.type===0){
    const everyone=t.permission_overwrites?.find(p=>p.id===guild && p.type===0);
    if(BigInt(everyone?.deny||0)&1024n)return;
    throw Error('Review channel must restrict View Channel');
  }
  if(t.type!==11 || t.parent_id===env.DRIVING_FORUM_ID || t.parent_id===supportForum)throw Error('Staff-only thread required');
  const parent=await discordTags(env,'/channels/'+t.parent_id);
  const everyone=parent.permission_overwrites?.find(p=>p.id===guild && p.type===0);
  if(!(BigInt(everyone?.deny||0)&1024n))throw Error('Review forum must restrict View Channel');
}
const urlFor=id=>'https://discord.com/channels/'+guild+'/'+id;
const clean=text=>String(text).replace(/https?:\/\/\S+/gi,'[link omitted]').replace(/<[@#][^>]+>/g,'[mention omitted]').slice(0,1800);
export function reportDetails(message,bot){
  if(message.author?.id!==bot || !message.author?.bot)return null;
  const embeds=message.embeds||[];
  const fields=embeds.flatMap(embed=>embed.fields||[]);
  // StarBot already accepted this ticket from Companion; avoid offering it back.
  if(fields.some(f=>f.name==='Companion report' && new RegExp('^https://discord\\.com/channels/'+guild+'/\\d{17,20}$').test(f.value)))return null;
  const by=fields.find(f=>/^(by|reporter|submitted by|requested by)$/i.test(f.name.trim()))?.value;
  const reporter=/^<@!?(\d{17,20})>/.exec(by||message.content||'')?.[1];
  if(!reporter)return null;
  const metadata=/wiki|related article|assigned|route (?:link|tracker|id)|donation|reported by|^by$|^reporter$|^submitted by$|^requested by$/i;
  const body=text=>{
    const kept=String(text||'').split(/(?:potentially related wiki articles|mods route tracker|starpilot is free)/i)[0].replace(/[\s\[(\p{Extended_Pictographic}\uFE0F\u200D*_-]+$/u,'');
    return /[\p{L}\p{N}]/u.test(kept)?clean(kept):'';
  };
  const parts=[...embeds.flatMap(embed=>[body(embed.title),body(embed.description)]),
    ...fields.filter(f=>!metadata.test(f.name)).map(f=>body(f.value))].filter(Boolean);
  const observed=body(fields.find(f=>/^observed behavio[u]?r$/i.test(f.name.trim()))?.value)||parts[0];
  const opening=body((message.content||'').replace(/^<@!?\d+>/,'').trim());
  const sections=[opening,...embeds.map(embed=>body(embed.description)),
    ...fields.filter(field=>!metadata.test(field.name)&&body(field.value))
      .map(field=>'**'+clean(field.name)+'**\n'+body(field.value))].filter(Boolean);
  return {reporter,observed,summary:[opening,...parts].filter(Boolean).join('\n'),reportText:sections.join('\n\n')};

}
async function offer(store,env,thread,manual=false){
  const key='report:'+thread.id;
  const existing=await store.get(key);
  if(existing)return existing.state==='ignored' && manual?offerIgnored():false;
  return offerIgnored();
  async function offerIgnored(){
    const record=await drivingRecord(env,thread);
    if(!record)return false;
    if(!manual&&!record.matched){await store.put(key,{state:'ignored'});return false;}
    const reserved=await store.transaction(async tx=>{
      const old=await tx.get(key);
      if(old && !(manual&&old.state==='ignored'))return false;
      await tx.put(key,record);return true;
    });
    if(!reserved)return false;
    return deliverReview(store,env,key,record);
  }
}

async function drivingRecord(env,thread){
  const msg=await discordTags(env,'/channels/'+thread.id+'/messages/'+thread.id);
  const details=reportDetails(msg,env.DRIVING_REPORT_BOT_ID);
  if(!details)return null;
  const title=clean(thread.name||'');
  const match=discover([title,details.summary].join('\n'));
  details.observed ||= title;
  return {...details,source:thread.id,sourceTitle:title,state:'offering',attempted:Date.now(),matched:Boolean(match),category:match?.category||'Staff referral',evidence:match?.evidence||details.summary.slice(0,450)};
}
const drivingTypes={ios:['iOS','ios'],android:['Android','android'],galaxy:['Galaxy'],starport:['StarPort','android'],controller:['Bluetooth controller']};
async function chooseType(store,env,source,value){
  if(!Object.hasOwn(drivingTypes,value))return 'Choose a valid report type.';
  const thread=await discordTags(env,'/channels/'+source);
  if(thread.guild_id!==guild||thread.parent_id!==env.DRIVING_FORUM_ID)return 'Use this command in a driving report thread.';
  const key='report:'+source;
  const current=await store.get(key);
  if(current?.destination||['creating','created','moved'].includes(current?.state))return;
  const fresh=['offering','pending'].includes(current?.state)?current:await drivingRecord(env,thread);
  if(!fresh)return 'The original StarBot summary is unavailable.';
  const [category,platform]=drivingTypes[value];
  await store.put(key,{...fresh,state:'pending',category,platform:platform||fresh.platform});
}

async function deliverReview(store,env,key,record){
  const buttons={type:1,components:[['leave','Leave as is',2],['move','Move to Companion Logs',1]].map(([action,label,style])=>({type:2,style,label,custom_id:'refer:'+action+':'+record.source}))};
  const reviewers=[...new Set([env.REPORT_MAINTAINER_ID,env.ANDROID_REPORT_MAINTAINER_ID,env.FIRESTAR_DISCORD_USER_ID].filter(id))];
  const text=['**Possible '+record.category+' report**',record.evidence,'','[Open driving report]('+urlFor(record.source)+')',
    reviewers.map(user=>'<@'+user+'>').join(' ')].filter(Boolean).join('\n');
  const card=supportCard('',text,[],[buttons]);
  const sent=await botPost(env,env.COMPANION_REVIEW_THREAD_ID,{...card,flags:card.flags|4096,allowed_mentions:{parse:[],users:reviewers},nonce:record.source,enforce_nonce:true});
  if(!sent.ok)throw Error('Review delivery unconfirmed');
  const receipt=await sent.json();
  if(!receipt.id)throw Error('Missing review receipt');
  await acknowledgeReview(store,key,receipt.id);
  return true;
}
async function acknowledgeReview(store,key,receipt){
  await store.transaction(async tx=>{
    const current=await tx.get(key);
    if(current?.state==='offering'||current?.state==='pending')
      await tx.put(key,{...current,state:'pending',reviewMessage:receipt});
  });
}
async function recoverReview(store,env,key,record){
  const bot=await discordTags(env,'/users/@me');
  let before=record.reviewBefore;
  const messages=await discordTags(env,'/channels/'+env.COMPANION_REVIEW_THREAD_ID+'/messages?limit=100'+(before?'&before='+before:''));
  const match=messages.find(m=>m.author?.id===bot.id&&messageText(m).includes('[Open driving report]('+urlFor(record.source)+')'));
  if(match)return acknowledgeReview(store,key,match.id);
  const oldest=messages.at(-1)?.id;
  if(messages.length===100&&BigInt(oldest)>BigInt(record.source)){
    await store.transaction(async tx=>{
      const current=await tx.get(key);
      if(current?.state===record.state&&!current.reviewMessage)await tx.put(key,{...current,reviewBefore:oldest});
    });
    return;
  }
  // Reserve the retry so overlapping scans cannot both resend the card.
  const reserved=await store.transaction(async tx=>{
    const current=await tx.get(key);
    if(!current||current.state!==record.state||current.reviewMessage||current.attempted>Date.now()-60000)return false;
    await tx.put(key,{...current,state:'offering',attempted:Date.now(),reviewBefore:null});
    return true;
  });
  if(reserved)await deliverReview(store,env,key,record);
}
async function ensureGuildCommand(store,env,key,definition){
  const saved=await store.get(key);
  if(saved?.id||saved?.retryAfter>Date.now())return;
  await store.put(key,{retryAfter:Date.now()+300000});
  try{
    const app='1574857862872703088';
    const response=await fetch('https://discord.com/api/v10/applications/'+app+'/guilds/'+guild+'/commands',{
      method:'POST',redirect:'manual',signal:AbortSignal.timeout(10000),
      headers:{Authorization:'Bot '+env.DISCORD_BOT_TOKEN,'Content-Type':'application/json'},
      body:JSON.stringify(definition)
    });
    if(!response.ok)throw Error('HTTP '+response.status);
    const registered=await response.json();
    if(!id(registered.id)||registered.name!==definition.name||registered.type!==definition.type||registered.guild_id!==guild||registered.application_id!==app)
      throw Error('Invalid command receipt');
    await store.put(key,{id:registered.id});
  }catch(error){console.warn('Discord referral command registration pending',error.message);}
}
export async function pollReferrals(env){
  if(!configured(env))return;
  const res=await object(env).fetch('https://reports/referrals/scan',{method:'POST'});
  if(!res.ok)throw Error('Referral scan unavailable');
}
export async function referralStore(path,request,store,env){
  if(path==='/referrals/ticket'){
    const {channel}=await request.json();
    if(!id(channel))return Response.json(null,{status:400});
    const key='destination:'+channel;
    const cached=await store.get(key);
    if(cached)return Response.json(cached);
    // Tickets moved before the destination index was added are keyed by their driving thread.
    let startAfter;
    do{
      const page=await store.list({prefix:'report:',limit:100,...(startAfter&&{startAfter})});
      for(const [source,record] of page){
        startAfter=source;
        if(record.destination===channel&&['moved','created'].includes(record.state)&&id(record.reporter)&&['android','ios'].includes(record.platform)){
          const ticket={reporter:record.reporter,platform:record.platform};
          await store.put(key,ticket);
          return Response.json(ticket);
        }
      }
      if(page.size<100)break;
    }while(startAfter);
    return Response.json(null,{status:404});
  }
  if(path==='/referrals/retype'){
    const {channel,reporter,platform}=await request.json();
    if(!id(channel)||!id(reporter)||!['ios','android'].includes(platform))return Response.json(null,{status:400});
    await store.put('destination:'+channel,{reporter,platform});
    return Response.json({ok:true});
  }
  if(path==='/referrals/legacy-starport')return Response.json(await moveLegacy(store,env,await request.json()));
  if(!configured(env))return Response.json({message:'Referral review is awaiting setup.'},{status:503});
  env=await resolveSource(store,env);
  await staffDestination(env);
  if(path.endsWith('/scan')){
    await ensureGuildCommand(store,env,'refer-command-v1',{name:command,type:3});
    await ensureGuildCommand(store,env,'test-app-command-v1',{name:'test-app',type:1,description:'Ask the reporter to test the latest available iPhone or Android app beta'});
    await ensureGuildCommand(store,env,'report-type-command-v1',{name:'change-report-type',type:1,description:'Move this Companion ticket to another report type'});
    await ensureGuildCommand(store,env,'staff-action-command-v1',{name:'companion-staff-action',type:1,description:'Open Staff Actions privately for this Companion ticket'});
    await ensureGuildCommand(store,env,'open-ticket-command-v1',openTicketDefinition);
    const start=await store.get('start');
    if(!start){await store.put('start',Date.now());return Response.json({ready:true});}
    const {threads}=await discordTags(env,'/guilds/'+guild+'/threads/active');
    const candidates=threads.filter(t=>t.parent_id===env.DRIVING_FORUM_ID && id(t.id) && Number(BigInt(t.id)>>22n)+1420070400000>=start);
    let examined=0;
    for(const t of candidates){
      const key='report:'+t.id;
      const record=await store.get(key);
      if(record && (!['offering','pending'].includes(record.state)||record.reviewMessage||record.attempted>Date.now()-60000))continue;
      if(examined++>=8)break;
      const retry='retry:'+t.id;
      if((await store.get(retry))>Date.now()){examined--;continue;}
      try{if(record)await recoverReview(store,env,key,record);else await offer(store,env,t);}catch(error){console.warn('Referral review deferred',t.id,error.name);}finally{await store.put(retry,Date.now()+300000);}
    }
    return Response.json({ok:true});
  }
  const {action:requested,source,actor,value}=await request.json();
  const choice=['type','reviewType'].includes(requested)?'move':requested;
  if(requested==='type'&&id(source)){
    const message=await chooseType(store,env,source,value);
    if(message)return Response.json({message});
  }
  const selected=['ios','android'].includes(choice)?choice:null;
  const action=(selected||choice==='retry')?'move':choice;
  if(!id(source)||!id(actor))return Response.json({message:'Invalid referral.'});
  if(action==='manual'){
    const thread=await discordTags(env,'/channels/'+source);
    if(thread.guild_id!==guild||thread.parent_id!==env.DRIVING_FORUM_ID)return Response.json({message:'Use this command in a driving report thread.'});
    const offered=await offer(store,env,thread,true);
    return Response.json({message:offered?'Sent to staff review.':'Already reviewed or the original StarBot summary is unavailable.'});
  }
  const key='report:'+source;
  if(!['leave','move'].includes(action))return Response.json({message:'Unknown referral action.'});
  if(choice==='retry'){
    await store.transaction(async tx=>{
      const current=await tx.get(key);
      if(current?.state==='creating'&&current.retryAllowed)await tx.put(key,{...current,state:'pending',retryAllowed:false});
    });
  }
  const previous=await store.get(key);
  if(action==='move'&&previous?.destination)return finishMove(store,env,key,previous);
  if(action==='move'&&previous?.state==='creating')return recoverMove(store,env,key,previous);
  // Leaving a report stops review reminders but still permits a later move.
  const canAct=record=>!record?.destination&&(['offering','pending'].includes(record?.state)||(action==='move'&&record?.state==='dismissed'));
  if(!canAct(previous)){
    const by=previous?.actor&&id(previous.actor)?' by <@'+previous.actor+'>':'';
    if(previous?.destination)return Response.json({message:'This referral was already moved to Companion support'+by+'. '+'[Open the Companion ticket]('+urlFor(previous.destination)+')'});
    if(previous?.state==='dismissed')return Response.json({message:'This referral was already left in driving feedback'+by+'.'});
    return Response.json({message:'This referral has already been handled.'});
  }
  if(requested==='move')return Response.json({message:'Choose the Companion report type. This creates a Companion ticket and closes the driving thread.',chooseType:true});
  if(requested==='reviewType'&&!Object.hasOwn(drivingTypes,value))return Response.json({message:'Choose a valid report type.'});
  const [category,fixedPlatform]=requested==='reviewType'?drivingTypes[value]:[previous.category];
  const reportKind=category==='StarPort'?'starport':category==='Bluetooth controller'?'controller':'connection';
  const evidence=[previous.sourceTitle,previous.observed,previous.summary].join(' ');
  const apple=/\b(?:iphone[s]?|ios|car[ -]?play)\b/i.test(evidence);
  const android=/\bandroid\b/i.test(evidence);
  const inferred=apple===android?null:apple?'ios':'android';
  // Match /open-ticket's optional phone default for Galaxy and controller reports.
  const platform=fixedPlatform||selected||previous.platform||(reportKind==='starport'?'android':inferred)||(requested==='reviewType'?'ios':null);
  if(action==='move'&&!platform)return Response.json({message:'Choose the phone platform for this ticket.',choosePlatform:true});
  const details=[previous.observed,previous.reportText||previous.summary,previous.sourceTitle].filter(Boolean).join('\n');
  const title=action==='move'
    ? category+' — '+(await issueSummary(env.AI,details,details.replace(/\*\*[^*]+\*\*/g,''))).slice(0,68)
    : previous.title;
  const record=await store.transaction(async tx=>{
    const current=await tx.get(key);
    if(!canAct(current))return null;
    await tx.put(key,{...current,category,state:action==='leave'?'dismissed':'creating',actor,platform,title,reportKind,created:Date.now()});
    return {...current,category};
  });
  if(!record)return Response.json({message:'Another staff action is already in progress.'});
  if(action==='leave')return Response.json({message:'Left in driving feedback. You can still select Move to Companion Logs on the original review.'});
  const tags=reportKind==='connection'
    ? [supportTags.Open,supportTags[platform==='ios'?'iOS':'Android'],...(record.category==='Galaxy'?[supportTags.Galaxy]:[])]
    : galaxyReportTags(env,reportKind,platform);
  const recipients=[...new Set([record.reporter,env.REPORT_MAINTAINER_ID,env.ANDROID_REPORT_MAINTAINER_ID].filter(id))];
  const original=record.reportText||record.summary||record.observed;
  const assignee=reportKind==='controller'?env.CONTROLLER_REPORT_MAINTAINER_ID:platform==='android'?env.ANDROID_REPORT_MAINTAINER_ID??env.REPORT_MAINTAINER_ID:env.REPORT_MAINTAINER_ID;
  const embed=ticketEmbed({title:record.category+' support',text:original,by:record.reporter,assignee,fields:[{name:'Moved from',value:'[Original driving report]('+urlFor(source)+')'}]});
  let receipt;
  try{receipt=await botPost(env,supportForum,{content:recipients.map(user=>'<@'+user+'>').join(' '),embeds:[embed],components:caseButtons(record.reporter,platform),thread_name:title,applied_tags:tags,allowed_mentions:{parse:[],users:recipients}});}
  catch{return Response.json({message:'Ticket delivery is uncertain. Choose Move again in a minute to check Discord.'});}
  if(!receipt.ok){
    if(receipt.status>=400&&receipt.status<500)await store.put(key,record);
    return Response.json({message:'Discord did not confirm the Companion ticket. Check the forum before retrying.'});
  }
  const destination=(await receipt.json()).channel_id;
  const moved={...record,actor,state:'created',destination,title,platform,reportKind,created:Date.now()};
  await store.put(key,moved);
  return finishMove(store,env,key,moved);
}

async function recoverMove(store,env,key,record){
  if(record.created>Date.now()-60000)return Response.json({message:'Discord is still confirming the ticket. Choose Move again in a minute.'});
  const bot=await discordTags(env,'/users/@me');
  const active=await discordTags(env,'/guilds/'+guild+'/threads/active');
  const title=record.title||record.category+' — '+record.observed.replace(/\s+/g,' ').slice(0,68);
  async function find(threads){
    for(const thread of threads){
      if(thread.parent_id!==supportForum||thread.owner_id!==bot.id||!(thread.name===title||thread.name===ticketTitle(title,ticketStates.new)))continue;
      const opener=await discordTags(env,'/channels/'+thread.id+'/messages/'+thread.id);
      if(opener.author?.id===bot.id&&messageText(opener).includes('[Original driving report]('+urlFor(record.source)+')'))return thread.id;
    }
  }
  let destination=await find(active.threads);
  if(!destination){
    const archive=await discordTags(env,'/channels/'+supportForum+'/threads/archived/public?limit=100');
    destination=await find(archive.threads);
    if(!destination&&archive.has_more&&!(Date.parse(archive.threads.at(-1)?.thread_metadata?.archive_timestamp)<(record.created||Number(BigInt(record.source)>>22n)+1420070400000)))return Response.json({message:'Delivery is uncertain. Staff should check archived Companion tickets before retrying.'});
  }
  if(!destination){
    await store.transaction(async tx=>{
      const current=await tx.get(key);
      if(current?.state==='creating'&&current.created===record.created)await tx.put(key,{...current,retryAllowed:true});
    });
    // A renamed ticket might exist. Never blindly repeat a forum creation.
    return Response.json({message:'No matching ticket was confirmed. Check the Companion forum for a renamed ticket. If none exists, choose Retry creation.',retryMove:true});
  }
  const recovered={...record,title,destination,state:'created',created:record.created||Date.now(),
    platform:record.platform||(record.category==='StarPort'||/android/i.test(record.observed)?'android':'ios'),
    reportKind:record.reportKind||(record.category==='StarPort'?'starport':record.category==='Bluetooth controller'?'controller':'connection')};
  await store.put(key,recovered);
  return finishMove(store,env,key,recovered);
}

async function finishMove(store,env,key,record){
  if(record.state!=='moved'){
    const owner=env.REPORTS.get(env.REPORTS.idFromName(record.reporter));
    const result=await owner.fetch('https://reports/register-referral',{method:'POST',body:JSON.stringify({
      id:record.destination,title:record.title,platform:record.platform,reportKind:record.reportKind,created:record.created,reporter:record.reporter
    })});
    if(!result.ok)throw Error('Could not register Companion ticket');
    await store.put('destination:'+record.destination,{reporter:record.reporter,platform:record.platform});
    await store.put(key,{...record,state:'moved'});
  }
  const link='[Open the Companion ticket]('+urlFor(record.destination)+')';
  if(record.sourceClosed)return Response.json({message:'Driving thread closed. '+link});
  try{
    const path='/channels/'+record.source;
    const thread=await discordTags(env,path);
    if(thread.id!==record.source || thread.type!==11 || thread.guild_id!==guild || thread.parent_id!==env.DRIVING_FORUM_ID)
      throw Error('Original driving thread could not be verified.');
    const forum=await discordTags(env,'/channels/'+thread.parent_id);
    const tags=forum.available_tags||[];
    const closed=tags.filter(tag=>tag.name.trim().toLowerCase()==='closed');
    if(closed.length>1)throw Error('The driving forum has multiple Closed tags.');
    const patch={archived:true};
    const remove=tags.filter(tag=>{
      const name=tag.name.trim().toLowerCase();
      return /^(?:[^a-z0-9]*)(?:waiting for dev(?:eloper)?s?)\s*$/.test(name)
        || (closed.length && ['open','in progress'].includes(name));
    }).map(tag=>tag.id);
    const applied=thread.applied_tags.filter(tag=>!remove.includes(tag));
    if(closed.length&&!applied.includes(closed[0].id))applied.push(closed[0].id);
    if(applied.length>5)throw Error('The driving thread has no room for its Closed tag.');
    if(applied.length!==thread.applied_tags.length||applied.some(tag=>!thread.applied_tags.includes(tag)))patch.applied_tags=applied;
    let postedNotice=false;
    if(!record.moveNotice){
      const notice=supportCard('','**Your report moved to Companion support**\nThe Companion support team handles this issue. We copied your report into their forum, so there is no need to submit it again. This driving thread is closing. Use the link below to see your report and reply to the team.\n\n'+link,[]);
      const sent=await botPost(env,record.source,{...notice,flags:notice.flags|4096,allowed_mentions:{parse:[]},nonce:'move-'+record.source,enforce_nonce:true});
      if(!sent.ok)return Response.json({message:'Companion ticket created. Discord did not confirm the notice in the original thread. Check Send Messages in Threads and retry Move. '+link});
      const receipt=await sent.json();
      if(!id(receipt.id)||receipt.channel_id!==record.source)throw Error('Missing move notice receipt');
      record={...record,state:'moved',moveNotice:receipt.id};
      await store.put(key,record);
      postedNotice=true;
    }
    if(postedNotice || !thread.thread_metadata?.archived || patch.applied_tags){
      const updated=await discordTags(env,path,patch);
      if(updated.id!==record.source || !updated.thread_metadata?.archived || updated.applied_tags?.some(tag=>remove.includes(tag)) || (closed.length&&!updated.applied_tags?.includes(closed[0].id)))
        throw Error('Discord did not confirm the close.');
    }
    await store.put(key,{...record,state:'moved',sourceClosed:true});
    return Response.json({message:'Driving thread closed. '+link});
  }catch{
    return Response.json({message:'Companion ticket created. Closing the driving thread could not be confirmed. Check the forum permissions and tags, then choose Move again to retry. '+link});
  }
}

// Legacy StarPort reused one forum thread per device. Migrate the selected message only.
export function legacyStarPortPost(message){
  if(!id(message?.webhook_id)||!message.author?.bot||!/^\*\*StarPort logs from [^\n]+\*\*\r?$/m.test(message.content||''))return null;
  const zip=message.attachments?.find(a=>/^starpilot-starport-logs-[\w-]+\.zip$/i.test(a.filename));
  if(!zip)return null;
  return {zip,note:/(?:^|\n)Note: ([\s\S]*?)(?:\r?\nFollow-up:|$)/.exec(message.content)?.[1]?.trim()||'StarPort diagnostics',
    handle:/\nFollow-up: Discord `([\w.#-]+)`\s*$/.exec(message.content)?.[1]};
}

async function moveLegacy(store,env,{channel,message,reporter}){
  if(![channel,message,reporter].every(id))return {message:'Choose a Discord member for this report.'};
  const thread=await discordTags(env,'/channels/'+channel);
  if(thread.type!==11||thread.guild_id!==guild)return {message:'Select a report in the original StarPort forum.'};
  const parent=await discordTags(env,'/channels/'+thread.parent_id);
  if(parent.type!==15||parent.guild_id!==guild||parent.name!=='starport-reports')return {message:'Select a message in #starport-reports.'};
  const member=await discordTags(env,'/guilds/'+guild+'/members/'+reporter);
  if(member.user?.id!==reporter||member.user.bot)return {message:'Choose the member who submitted the report.'};
  const key='legacy-starport:'+message;
  const record=await store.transaction(async tx=>{
    const existing=await tx.get(key);
    if(existing)return existing;
    const fresh={reference:crypto.randomUUID(),reporter};
    await tx.put(key,fresh);
    return fresh;
  });
  if(record.reporter!==reporter)return {message:'Another staff action already selected a different reporter for this post.'};
  let link=record.link;
  if(!link){
    const post=await discordTags(env,'/channels/'+channel+'/messages/'+message);
    const details=legacyStarPortPost(post);
    if(!details||post.channel_id!==channel)return {message:'The original StarPort report or ZIP is unavailable.'};
    const {zip,note}=details;
    const url=new URL(zip.url);
    if(url.origin!=='https://cdn.discordapp.com'||!url.pathname.startsWith('/attachments/'+channel+'/')||!(zip.size>0&&zip.size<=10*1024*1024))
      return {message:'The original ZIP is unavailable or exceeds 10 MB.'};
    const archive=await fetch(url,{redirect:'error',signal:AbortSignal.timeout(15000)});
    if(!archive.ok)return {message:'Discord could not download the original ZIP. Retry the command.'};
    const file=await archive.blob();
    if(file.size!==zip.size)return {message:'Discord returned an incomplete ZIP. Retry the command.'};
    const form=new FormData();
    form.set('metadata',JSON.stringify({user:{id:reporter,username:member.user.username},platform:'android',source:'starport',
      reference:record.reference,description:note,deviceCapture:true}));
    form.set('archive',file,zip.filename);
    const owner=env.REPORTS.get(env.REPORTS.idFromName(reporter));
    const submission=await owner.fetch('https://reports/submit-stage',{method:'POST',body:form});
    const receipt=await submission.json();
    if(!submission.ok||!receipt.sent)return {message:receipt.error||'Could not confirm the Companion ticket.'};
    link=receipt.threadURL;
    await store.put(key,{...record,link});
  }
  const ticket='[Open the Companion ticket]('+link+')';
  if(!record.notified){
    const text='**Your StarPort report moved to Companion support**\n<@'+reporter+'>, we copied your note and logs. '+ticket+' to follow up. If staff ask for fresh logs, update your comma to the latest [StarPilotHQ testing branch](https://github.com/StarPilotHQ/StarPilot/tree/testing), then open Galaxy’s StarPort support page.';
    const notice=await botPost(env,channel,{...supportCard('',text,[]),message_reference:{message_id:message},allowed_mentions:{parse:[],users:[reporter],replied_user:false},nonce:'sp-'+message,enforce_nonce:true});
    if(!notice.ok)return {message:'Ticket created. Retry the command to post the link in the original thread. '+ticket};
    await store.put(key,{...record,link,notified:true});
  }
  return {message:'StarPort report transferred. '+ticket};
}

export function isReferral(i){
  return (i.type===3 && /^legacy-starport:\d{17,20}$/.test(i.data?.custom_id||'')) || (i.type===2 && i.data?.type===3 && i.data.name===command) || (i.type===3 && /^refer:(leave|move|retry|ios|android|type|reviewType):\d{17,20}$/.test(i.data?.custom_id||''));
}
export async function referralInteraction(i,env,ctx){
  const inReview=configured(env)&&i.guild_id===guild&&i.channel_id===env.COMPANION_REVIEW_THREAD_ID;
  const card=(text,controls=[])=>inReview
    ? {...supportCard('',text,[],controls,0x5865f2),allowed_mentions:{parse:[]}}
    : privateCard(text,controls);
  const reply=text=>Response.json({type:4,data:card(text)});
  const manual=i.type===2;
  const legacySelect=i.type===3 && /^legacy-starport:\d{17,20}$/.test(i.data?.custom_id||'');
  const [,action,source]=manual?['','manual',i.channel_id]:(i.data?.custom_id||'').split(':');
  const inSource=!manual&&!legacySelect&&i.channel_id===source;
  if(!configured(env)||i.guild_id!==guild||(!manual && !legacySelect && !inSource && i.channel_id!==env.COMPANION_REVIEW_THREAD_ID))return reply('Use the configured support review thread.');
  if(action==='type'&&!inSource)return reply('Use this command in a driving report thread.');
  if(action==='reviewType'&&!inReview)return reply('Use the configured support review thread.');
  const settings=env.REPORTS.get(env.REPORTS.idFromName('companion-bot-setup'));
  const sage=await settings.fetch('https://reports/sage-role');
  if(!sage.ok || !i.member?.roles?.includes((await sage.json()).id))return reply('This action requires StarPilot Sage.');
  const target=i.data?.target_id;
  const oldPost=manual && legacyStarPortPost(i.data?.resolved?.messages?.[target]);
  if(oldPost && id(target)){
    const hint=oldPost.handle?' The submitted handle was **'+oldPost.handle+'**.':'';
    const picker={type:1,components:[{type:5,custom_id:'legacy-starport:'+target,placeholder:'Select the reporter to move this report',min_values:1,max_values:1}]};
    return Response.json({type:4,data:privateCard('**Confirm the StarPort reporter**'+hint+' Select their Discord account to copy this note and ZIP to Companion support.',[picker])});
  }
  ctx.waitUntil((async()=>{
    let controls=[];
    let text='Could not confirm this referral. Check the review thread.';
    try{
      const res=legacySelect ? await object(env).fetch('https://reports/referrals/legacy-starport',{method:'POST',body:JSON.stringify({channel:i.channel_id,message:i.data.custom_id.split(':')[1],reporter:i.data.values?.[0]})}) : await object(env).fetch('https://reports/referrals/action',{method:'POST',body:JSON.stringify({action,source,actor:i.member.user.id,value:i.data?.values?.[0]})});
      const result=await res.json();
      text=result.message||text;
      if(result.chooseType)controls=[companionTypePicker('refer:reviewType:'+source)];
      const choices=result.choosePlatform?[['ios','iOS'],['android','Android']]:result.retryMove?[['retry','Retry creation']]:[];
      if(choices.length)controls=[{type:1,components:choices.map(([key,label])=>({type:2,style:2,label,custom_id:'refer:'+key+':'+source}))}];
    }finally{
      await fetch('https://discord.com/api/v10/webhooks/'+i.application_id+'/'+i.token+'/messages/@original',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({...card(text,controls),content:null,embeds:[]})});
    }
  })());
  return Response.json(inReview?{type:5}:{type:5,data:{flags:64}});
}
