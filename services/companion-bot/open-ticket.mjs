import {issueSummary} from './issue-summary.mjs';
import {botPost,privateCard} from './bot-delivery.mjs';
import {caseButtons} from './case-actions.mjs';
import {discordTags,galaxyReportTags,supportForum,supportTags} from './thread-tags.mjs';

const guild='1387432184121393333';
export const openTicketCommand='open-ticket';
const types={
  ios:['iPhone app','iOS'], android:['Android app','Android'], galaxy:['Galaxy connection','Galaxy'],
  starport:['StarPort','StarPort'], controller:['Bluetooth controller','Bluetooth controller'],
};
const id=value=>/^\d{17,20}$/.test(value||'');

export const openTicketDefinition={
  name:openTicketCommand, type:1,
  description:'Open a Companion support ticket for a member',
  options:[
    {type:6,name:'member',description:'Who the ticket is for',required:true},
    {type:3,name:'type',description:'Report type',required:true,choices:Object.entries(types).map(([value,[name]])=>({name,value}))},
    {type:3,name:'issue',description:'What the member is seeing',required:true,max_length:1500},
    {type:3,name:'phone',description:'Member’s phone, for Galaxy or controller tickets',required:false,choices:[{name:'iPhone',value:'ios'},{name:'Android',value:'android'}]},
  ],
};

export function ticketPlan(env,type,phone){
  if(!types[type])return null;
  const platform=['ios','android'].includes(type)?type:type==='starport'?'android':phone==='android'?'android':'ios';
  const reportKind={starport:'starport',controller:'controller'}[type]||'connection';
  const tags=type==='galaxy'||reportKind!=='connection'
    ? galaxyReportTags(env,reportKind,platform)
    : [supportTags.Open,supportTags[platform==='ios'?'iOS':'Android']];
  const maintainer=reportKind==='controller'?env.CONTROLLER_REPORT_MAINTAINER_ID:platform==='android'?env.ANDROID_REPORT_MAINTAINER_ID??env.REPORT_MAINTAINER_ID:env.REPORT_MAINTAINER_ID;
  return {platform,reportKind,tags,label:types[type][0],prefix:types[type][1],maintainer:id(maintainer)?maintainer:null};
}

export async function openTicket(env,{member,type,phone,issue,actor}){
  if(!id(member)||!id(actor))return 'Choose a server member.';
  const text=String(issue||'').trim();
  if(!text)return 'Describe the issue.';
  const plan=ticketPlan(env,type,phone);
  if(!plan)return 'Choose a report type.';
  const found=await discordTags(env,'/guilds/'+guild+'/members/'+member).catch(()=>null);
  if(found?.user?.id!==member)return 'That member is not in the server.';
  if(found.user.bot)return 'Choose a person, not a bot.';
  const title=(plan.prefix+' — '+(await issueSummary(env.AI,text)).slice(0,68)).slice(0,98);
  const notify=[...new Set([member,plan.maintainer].filter(user=>user&&user!==actor))];
  const mentions=[member,...notify.filter(user=>user!==member)].map(user=>'<@'+user+'>').join(' ');
  const content=mentions+'\n\n**'+plan.label+' support**\n<@'+actor+'> opened this ticket for you so the Companion support team can help. You can reply in this thread with updates.\n\n'+text;
  const sent=await botPost(env,supportForum,{content,components:caseButtons(member,plan.platform),thread_name:title,applied_tags:plan.tags,allowed_mentions:{parse:[],users:notify}});
  if(!sent.ok)return 'Discord did not confirm the ticket. Check the forum before retrying.';
  const channel=(await sent.json()).channel_id;
  const link='[Open the ticket](https://discord.com/channels/'+guild+'/'+channel+')';
  const reporter=found.nick||found.user.global_name||found.user.username;
  const owner=env.REPORTS.get(env.REPORTS.idFromName(member));
  const saved=await owner.fetch('https://reports/register-referral',{method:'POST',body:JSON.stringify({
    id:channel,title,platform:plan.platform,reportKind:plan.reportKind,created:Date.now(),reporter
  })});
  if(!saved.ok)return 'Ticket opened, but Staff Actions could not be linked. '+link;
  const referrals=env.REPORTS.get(env.REPORTS.idFromName('driving-referral-review'));
  const indexed=await referrals.fetch('https://reports/referrals/retype',{method:'POST',body:JSON.stringify({channel,reporter:member,platform:plan.platform})}).catch(()=>null);
  return 'Opened a ticket for <@'+member+'> under '+plan.label+'. '+link+(indexed?.ok?'':' Use Staff Actions on the ticket card until the slash commands catch up.');
}

export function openTicketInteraction(i,env,ctx){
  if(i.guild_id!==guild)return Response.json({type:4,data:privateCard('Use this command in the StarPilot server.')});
  const option=name=>i.data?.options?.find(o=>o.name===name)?.value;
  ctx.waitUntil((async()=>{
    let text='Could not confirm the ticket. Check the forum before retrying.';
    try{
      const settings=env.REPORTS.get(env.REPORTS.idFromName('companion-bot-setup'));
      const role=await settings.fetch('https://reports/sage-role');
      if(!role.ok||!i.member?.roles?.includes((await role.json()).id))text='Opening tickets requires the StarPilot Sage role.';
      else text=await openTicket(env,{member:option('member'),type:option('type'),phone:option('phone'),issue:option('issue'),actor:i.member.user?.id});
    }catch(error){
      console.warn('Open ticket failed',error.message);
      text='Could not open the ticket: '+error.message;
    }finally{
      await fetch('https://discord.com/api/v10/webhooks/'+i.application_id+'/'+i.token+'/messages/@original',{
        method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({...privateCard(text),content:null,embeds:[]}),redirect:'manual'});
    }
  })());
  return Response.json({type:5,data:{flags:64}});
}
