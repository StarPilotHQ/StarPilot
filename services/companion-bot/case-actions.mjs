import {updateComma} from './galaxy-log-request.mjs';
import {botPost,supportCard,privateCard,ticketStates,ticketTitle} from './bot-delivery.mjs';
import {discordTags, getReportThread, supportForum, supportTags} from './thread-tags.mjs';
import {issueDriveLink, sendDriveInvite} from './drive-logs.mjs';

const titles = {
  note:'Additional Report', tags:'Apply tags', working:'Mark in progress', assign:'Assign someone', unassign:'Clear assignment', priority:'Set Priority', status:'Change Status',
  awaiting:'Awaiting deploy', investigate:'Further investigation', overview:'Report overview', question:'Ask the reporter', testing:'Request User Testing', commaTesting:'Request Comma Testing', appTesting:'Test latest app beta', rename:'Rename Thread', reportType:'Change report type', duplicate:'Link Duplicate',
  appLogs:'Request Phone App Logs', connection:'Request Comma Connection Logs', controller:'Request Controller Logs', starport:'Request StarPort Logs', removeTags:'Remove topic tags'
};
const staffActions = [
  ["tags", "🏷️", "Add topic tags to this report."],
  ["working", "🛠️", "Show that you’re working on this report."],
  ["assign", "👤", "Choose and notify a staff member."],
  ["priority", "🚦", "Set priority from 0 (highest) to 5, or clear it."],
  ["status", "📋", "Open, mark in progress, or close and archive this report."],
  ["question", "💬", "Ask the reporter for more information."],
  ["testing", "🧪", "Send the reporter your test steps and build details."],
  ["appTesting", "📱", "Ask the reporter to try the latest phone app beta."],
  ["commaTesting", "🚗", "Ask the reporter to update their comma and test again."],
  ["appLogs", "📲", "Request fresh logs from the reporter’s phone app."],
  ["connection", "📶", "Request comma logs for pairing, Wi-Fi, or device discovery."],
  ["controller", "🎮", "Request Bluetooth or USB logs for a physical controller."],
  ["starport", "🖥️", "Request StarPort session logs for Android Auto projection."],
  ["awaiting", "📦", "Record a fix that’s waiting for release."],
  ["investigate", "🔎", "Mark the report for further investigation."],
  ["overview", "🗂️", "Privately view status, priority, assignment, and diagnostics."],
  ["rename", "✏️", "Change the title displayed in the forum."],
  ["reportType", "🔀", "Move this report to another report type."],
  ["duplicate", "🔗", "Link this duplicate to the original report."],
  ["unassign", "👥", "Clear the current staff assignment."],
  ["removeTags", "➖", "Remove selected topic tags."],
];
const reportTypes={
  ios:['iPhone app','iOS'], android:['Android app','Android'], galaxy:['Galaxy connection','Galaxy'],
  starport:['StarPort','StarPort'], controller:['Bluetooth controller','Bluetooth controller'], driving:['Driving report'],
};
const typePrefix=/^(?:iOS|Android|Galaxy|StarPort|Bluetooth controller|Phone app|Staff referral) — /;
const statusNames=['Open','In Progress','Closed'];
const row = component => ({type:1,components:[component]});
const ephemeral = (content,controls) => Response.json({type:4,data:privateCard(content,controls)});
const idPattern = /^\d{1,20}$/;

export function reporterButtons(user,platform,channel) {
  const button=(action,label,style)=>({type:2,style,label,custom_id:['case',user,platform,action,channel].join(':')});
  return {type:1,components:[button('feedback','Give feedback',1),button('fulfilled','My request is fulfilled',3)]};
}

export function caseButtons(user, platform) {
  const button = (action,label,style) => ({type:2,style,label,custom_id:['case',user,platform,action].join(':')});
  return [{type:1,components:[button('note',titles.note,2),button('menu','Staff Actions',1)]}];
}

function reportTypeCard(base,channel){
  const options=Object.entries(reportTypes).map(([value,[label]])=>({label,value}));
  return privateCard('**Change report type**',[row({type:3,custom_id:base+'reportType:'+channel,placeholder:'Choose the new report type',options})]);
}

export function companionTypePicker(custom_id){
  const options=Object.entries(reportTypes).filter(([value])=>value!=='driving').map(([value,[label]])=>({label,value}));
  return row({type:3,custom_id,placeholder:'Choose the new report type',options});
}

function drivingTypeCard(channel){
  return privateCard('**Move to Companion support**\nChoose the report type. This copies the report into a new Companion ticket and closes this driving thread.',[companionTypePicker('refer:type:'+channel)]);
}

function staffMenu(base,channel){
  const options=staffActions.map(([value,icon,description])=>({
    label:titles[value], value, description, emoji:{name:icon}
  }));
  return privateCard('**Staff Actions**',[row({type:3,custom_id:base+'pick:'+channel,placeholder:'Choose an action…',options})]);
}

export function privateStaffCommand(i,env,ctx){
  if(i.guild_id!=='1387432184121393333'||!idPattern.test(i.channel_id))return ephemeral('Open a Companion report thread.');
  ctx.waitUntil((async()=>{
    let card=privateCard('Could not find a saved Companion report for this thread.');
    try{
      const settings=env.REPORTS.get(env.REPORTS.idFromName('companion-bot-setup'));
      const role=await settings.fetch('https://reports/sage-role');
      if(!role.ok||!i.member?.roles?.includes((await role.json()).id)){
        card=privateCard('Staff Actions requires the StarPilot Sage role.');
      }else{
        card=await ticketStaffMenu(i,env)||card;
      }
    }catch(error){
      console.warn('Private staff menu lookup failed',i.channel_id,error.message);
      card=privateCard('Could not verify the ticket. Try Staff Actions on the report card.');
    }
    await fetch('https://discord.com/api/v10/webhooks/'+i.application_id+'/'+i.token+'/messages/@original',{
      method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({...card,content:null,embeds:[]}),redirect:'manual'});
  })());
  return Response.json({type:5,data:{flags:64}});
}

async function ticketStaffMenu(i,env){
  function commandCard(base,channel){
    if(i.data?.name==='change-report-type')return reportTypeCard(base,channel);
    if(i.data?.name!=='test-app')return staffMenu(base,channel);
    return privateCard('**Request app beta testing**',[row({type:2,style:1,label:'Prepare testing request',custom_id:base+'appTesting:'+channel})]);
  }
  if(i.channel?.parent_id&&i.channel.parent_id!==supportForum)return i.data?.name==='change-report-type'?drivingTypeCard(i.channel_id):undefined;
  const referrals=env.REPORTS.get(env.REPORTS.idFromName('driving-referral-review'));
  const response=await referrals.fetch('https://reports/referrals/ticket',{method:'POST',body:JSON.stringify({channel:i.channel_id})});
  const linked=response.ok?await response.json():null;
  if(linked&&idPattern.test(linked.reporter)&&['ios','android'].includes(linked.platform))
    return commandCard('case:'+linked.reporter+':'+linked.platform+':',i.channel_id);
  const thread=await getReportThread(env,i.channel_id);
  const path='/channels/'+thread.id+'/messages';
  const opener=await discordTags(env,path+'/'+thread.id).catch(()=>null);
  function controls(message){
    if(message?.author?.id!==i.application_id||message.channel_id!==thread.id)return;
    const items=(message.components||[]).flatMap(row=>row.components||[]);
    for(const item of items){
      const match=/^case:(\d{1,20}):(ios|android):menu(?::(\d{1,20}))?$/.exec(item.custom_id||'');
      if(match&&(!match[3]||match[3]===thread.id))return commandCard('case:'+match[1]+':'+match[2]+':',thread.id);
    }
  }
  const menu=controls(opener);
  if(menu)return menu;
  const platforms=thread.applied_tags.includes(supportTags.Android)?['android','ios']:['ios','android'];
  const sameThread=url=>typeof url==='string'&&new RegExp('^https://discord\\.com/channels/'+i.guild_id+'/'+thread.id+'/\\d+$').test(url);
  // Old webhooks posted the reporter and reference as text, before buttons existed.
  const reporter=/^Report from <@!?(\d{1,20})>/.exec(opener?.content||'')?.[1];
  const reference=/^Reference: ([a-f0-9-]{36})\s*$/im.exec(opener?.content||'')?.[1];
  if(reporter&&reference){
    const owner=env.REPORTS.get(env.REPORTS.idFromName(reporter));
    for(const platform of platforms){
      const result=await owner.fetch('https://reports/dashboard-record',{method:'POST',body:JSON.stringify({platform,userID:reporter,reference})});
      if(result.ok&&sameThread((await result.json()).threadURL))return commandCard('case:'+reporter+':'+platform+':',thread.id);
    }
  }
  const recent=await discordTags(env,path+'?limit=100').catch(()=>[]);
  const recentMenu=recent.map(controls).find(Boolean);
  if(recentMenu)return recentMenu;
  // Discord can omit an old webhook's text. Match the saved public thread URL instead.
  for(const platform of platforms){
    const index=env.REPORTS.get(env.REPORTS.idFromName('dashboard:'+platform));
    let cursor;
    do{
      const result=await index.fetch('https://reports/dashboard-list',{method:'POST',body:JSON.stringify({platform,cursor})});
      if(!result.ok)throw Error('Report index unavailable');
      const page=await result.json();
      const record=page.reports.find(r=>r.platform===platform&&idPattern.test(r.userID)&&sameThread(r.threadURL));
      if(record)return commandCard('case:'+record.userID+':'+platform+':',thread.id);
      cursor=page.cursor;
    }while(cursor);
  }
}

export async function caseInteraction(i,env,origin,ctx) {
  const [prefix,user,platform,command,bound] = (i.data?.custom_id||'').split(':');
  const channel=i.channel_id, actor=i.member?.user?.id;
  if(prefix!=='case'||!idPattern.test(user)||!idPattern.test(channel)||!idPattern.test(actor)||!['ios','android'].includes(platform)||
     (bound && bound!==channel)) return ephemeral('Open the original support thread.');
  const roles=i.guild_id==='1387432184121393333' && Array.isArray(i.member?.roles)?i.member.roles:[];
  let sage=false;
  if(roles.length){
    const settings=env.REPORTS.get(env.REPORTS.idFromName('companion-bot-setup'));
    const response=await settings.fetch('https://reports/sage-role');
    if(response.ok)sage=roles.includes((await response.json()).id);
  }
  const base=['case',user,platform].join(':')+':';
  const selected=command==='pick'?i.data.values?.[0]:command;
  const commaTesting=selected==='commaTesting';
  const appTesting=selected==='appTesting';
  const action=commaTesting||appTesting?'testing':selected;
  const reporterAction=['feedback','fulfilled'].includes(action);
  if(reporterAction && (actor!==user || bound!==channel))return ephemeral('Only the original reporter can respond to this request.');
  if(!reporterAction && (action==='note' ? actor!==user&&!sage : !sage)) return ephemeral(action==='note'?'Only the reporter or StarPilot Sage can add details.':'Staff Actions requires the StarPilot Sage role.');
  if(i.type===3 && command==='menu'){
    return Response.json({type:4,data:staffMenu(base,channel)});
  }
  if(!reporterAction&&!Object.hasOwn(titles,action))return ephemeral('Unknown support action.');
  if(i.type===3 && command==='pick' && action==='assign'){
    return ephemeral(titles[action], [row({type:5,custom_id:base+'assign:'+channel,placeholder:'Choose a server member'})]);
  }
  if(i.type===3 && command==='pick' && ['tags','removeTags'].includes(action)){
    const forum=await discordTags(env,'/channels/'+supportForum);
    const thread=await getReportThread(env,channel);
    const options=topicTags(forum).filter(t=>thread.applied_tags.includes(t.id)===(action==='removeTags')).map(t=>({label:t.name,value:t.id}));
    if(!options.length)return ephemeral('There are no topics available for that action.');
    return ephemeral(titles[action], [row({type:3,custom_id:base+action+':'+channel,placeholder:titles[action],max_values:Math.min(5,options.length),options})]);
  }
  if(i.type===3 && command==='pick' && action==='reportType')return Response.json({type:4,data:reportTypeCard(base,channel)});
  const choices={priority:['0','1','2','3','4','5','Clear'],status:['Open','In Progress','Closed'],reportType:Object.keys(reportTypes)};
  if(i.type===3 && command==='pick' && choices[action]){
    return ephemeral(titles[action], [row({type:3,custom_id:base+action+':'+channel,placeholder:titles[action],options:choices[action].map(value=>({label:value,value}))})]);
  }
  const prompts={question:'What do you need from the reporter?',feedback:'What did you find or what do you need?',note:'What happened?',testing:'Steps to test',awaiting:'Update for the reporter (optional)',rename:'New thread title',duplicate:'Original Discord thread link or ID'};
  if(i.type===3 && prompts[action]){
    const fields=[row({type:4,custom_id:'value',label:prompts[action],style:['note','testing','awaiting','feedback','question'].includes(action)?2:1,required:action!=='awaiting'&&!appTesting,max_length:action==='rename'?100:action==='duplicate'?200:1500})];
    if(!appTesting&&['awaiting','testing'].includes(action)){
      fields.push(row({type:4,custom_id:'build',label:'App build (optional)',placeholder:'e.g. iOS 2.0 (332)',style:1,required:false,max_length:120}),
        row({type:4,custom_id:'commit',label:'GitHub commit URL (optional)',placeholder:'https://github.com/owner/repo/commit/...',style:1,required:false,max_length:300}));
    }
    return Response.json({type:9,data:{title:titles[selected]||'Give feedback',custom_id:base+selected+':'+channel,components:fields}});
  }
  const value=['tags','removeTags'].includes(action)?i.data.values:i.type===5?i.data.components?.[0]?.components?.[0]?.value?.trim():i.data.values?.[0];
  if(prompts[action] && ((!value&&action!=='awaiting'&&!appTesting)||i.type!==5) || choices[action]&&!choices[action].includes(value))return ephemeral('Choose a valid value.');
  if(action==='assign'&&(!idPattern.test(value)||!i.data.resolved?.members?.[value]))return ephemeral('Choose a server member.');
  const fields=(i.data.components||[]).flatMap(r=>r.components||[]);
  const build=fields.find(field=>field.custom_id==='build')?.value?.trim();
  const commit=fields.find(field=>field.custom_id==='commit')?.value?.trim();
  if(commit&&!/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/commit\/[\da-f]{7,64}\/?$/i.test(commit))
    return ephemeral('Use a GitHub commit URL ending in the commit hash.');
  const owner=env.REPORTS.get(env.REPORTS.idFromName(user));
  ctx.waitUntil((async()=>{
    let content='Could not confirm the action. Check the thread before retrying.';
    try{
      const response=await owner.fetch('https://reports/case-action',{method:'POST',body:JSON.stringify({user,platform,channel,action,actor,value,build,commit,commaTesting,appTesting,interaction:i.id,origin})});
      content=(await response.json()).message||content;
    }catch(error){
      console.warn('Case action failed',channel,action,error.message);
      content='Could not finish the action: '+error.message;
    }finally{
      await fetch('https://discord.com/api/v10/webhooks/'+i.application_id+'/'+i.token+'/messages/@original',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({...privateCard(content),content:null,embeds:[]}),redirect:'manual'});
    }
  })());
  return Response.json({type:5,data:{flags:64}});
}

function topicTags(forum){
  const reserved=['Open','In Progress','Closed','iOS','Android'].map(name=>supportTags[name]);
  return (forum.available_tags||[]).filter(tag=>!reserved.includes(tag.id));
}

export async function caseAction(storage,env,b){
  const result=message=>Response.json({message});
  const {channel,platform,user,action,actor,value}=b;
  const key='thread:'+channel;
  const record=await storage.get(key);
  if(!record||(record.platform===undefined?'ios':record.platform)!==platform)return result('This ticket could not be verified.');
  if(['feedback','fulfilled'].includes(action)&&actor!==user)return result('Only the reporter can respond.');
  const thread=await getReportThread(env,channel);
  if(action==='overview'){
    const status=statusNames.find(name=>thread.applied_tags.includes(supportTags[name])) || 'No status tag';
    const summary=['**Report overview**', 'Status: '+status+(thread.thread_metadata?.archived?' (archived)':''),
      'Assigned to: '+(record.assignee?' <@'+record.assignee+'>':'Unassigned'), 'Priority: '+(record.priority??'Unset')];
    if(record.releaseStage)summary.push('Fix: '+record.releaseStage);
    if(record.build)summary.push('App build: '+record.build);
    if(record.commit)summary.push('[View commit]('+record.commit+')');
    if(record.duplicate)summary.push('Original thread: <#'+record.duplicate+'>');
    const diagnostics=await storage.get('latest-diagnostics:'+channel);
    if(diagnostics)summary.push('[Open latest private diagnostics]('+diagnostics+')');
    return result(summary.join('\n'));
  }
  const reopening=action==='status'&&value==='Open';
  if(thread.thread_metadata?.locked)return result('A moderator locked this thread. Unlock it in Discord first.');
  if((thread.applied_tags.includes(supportTags.Closed)||thread.thread_metadata?.archived)&&!reopening&&!(action==='status'&&value==='Closed'))
    return result('This report is closed or archived. Staff can use Change Status → Open to resume it.');
  if(b.appTesting && ['controller','starport'].includes(record.reportKind))return result('Use this action in a phone app report.');
  const fresh=await storage.transaction(async tx=>{
    const recent=await tx.get('case-interactions')||[];
    if(recent.includes(b.interaction))return false;
    await tx.put('case-interactions',[...recent.slice(-99),b.interaction]);return true;
  });
  if(!fresh)return result('This action was already received.');
  if(action==='appLogs'){
    const steps=platform==='android'
      ? 'Open the StarPilot Android app and go to **Debugging options → Report a problem**. If the last report is marked sent, tap **Start another report**. Describe what happened, choose this existing thread, then tap **Send report** and confirm the preview.'
      : 'Open StarPilot on your iPhone and go to **Settings → Logs & support → Report a problem on Discord**. Describe what happened and tap **Send**. Select this existing thread and tap **Send report**.';
    const instructions='**Fresh phone app logs requested**\nIf you can, reproduce the issue first. Sign in with the Discord account you used for this ticket.\n\n'+steps+'\n\nSupport staff receive the phone diagnostics privately.';
    const card=supportCard('<@'+user+'>',instructions,[reporterButtons(user,platform,channel)]);
    const sent=await botPost(env,channel,{...card,nonce:b.interaction,enforce_nonce:true,allowed_mentions:{parse:[],users:[user]}});
    return result(sent.ok?'Phone app log instructions sent.':'Could not confirm delivery of the phone app log instructions.');
  }
  if(['connection','controller','starport'].includes(action)){
    const link=await issueDriveLink(env,channel,b.origin,{userID:user,platform},action);
    const data=await link.json();
    if(!link.ok)return result(data.error||'Could not create the request.');
    await storage.transaction(async tx=>{
      const latest=await tx.get(key);
      await tx.put(key,{...latest,requestedLogKinds:{...latest.requestedLogKinds,[action]:Date.now()+86400000}});
    });
    const sent=await sendDriveInvite(env,channel,new URL(data.url).pathname.split('/').pop());
    return result(sent.ok?'Log instructions sent to this thread.':'Could not confirm delivery of the instructions.');
  }
  if(action==='reportType')return result(await changeReportType(storage,env,b,record,thread));
  let message, nextStatus;
  const patch={};
  const state=action==='fulfilled'?ticketStates.fulfilled
    :action==='status'&&value==='Closed'?ticketStates.closed
    :action==='investigate'||action==='status'&&value==='Open'?ticketStates.investigating
    :action==='testing'?ticketStates.testing
    :['awaiting','working'].includes(action)||action==='status'&&value==='In Progress'?ticketStates.reviewed:null;
  const rename=state&&thread.name?{name:ticketTitle(thread.name,state)}:{};
  if(action==='duplicate'){
    const target=/^https:\/\/discord\.com\/channels\/1387432184121393333\/(\d{1,20})(?:\/\d{1,20})?\/?$/.exec(value)?.[1]||value;
    if(!idPattern.test(target)||channel===target)return result('Choose a different support thread.');
    await getReportThread(env,target);
    patch.duplicate=target;
    message='Duplicate of <#'+target+'>.';
  }else if(action==='rename'){
    const currentState=Object.values(ticketStates).find(item=>thread.name?.startsWith(item.circle));
    await discordTags(env,'/channels/'+channel,{name:currentState?ticketTitle(value,currentState):value});
    patch.title=value;message='Renamed this report to '+value+'.';
  }else if(action==='assign'||action==='unassign'){
    patch.assignee=action==='assign'?value:null;
    message=patch.assignee?'Assigned to <@'+value+'>.':'Assignment cleared.';
  }else if(action==='tags'||action==='removeTags'){
    const allowed=topicTags(await discordTags(env,'/channels/'+supportForum));
    if(!Array.isArray(value)||!value.length||value.some(id=>!allowed.some(t=>t.id===id)))return result('Reopen Apply tags to see the current choices.');
    const tags=action==='removeTags'?thread.applied_tags.filter(id=>!value.includes(id)):[...new Set([...thread.applied_tags,...value])];
    if(tags.length>5)return result('Discord allows five tags. Remove a tag or choose fewer.');
    await discordTags(env,'/channels/'+channel,{applied_tags:tags});
    message=(action==='removeTags'?'Removed topics: ':'Added topics: ')+allowed.filter(t=>value.includes(t.id)).map(t=>t.name).join(', ')+'.';
  }else if(action==='priority'){
    patch.priority=value==='Clear'?null:value;
    message=patch.priority===null?'Priority cleared.':'Priority '+value+' (0 is highest).';
  }else if(action==='status'||['working','investigate','fulfilled'].includes(action)){
    const status=action==='fulfilled'?'Closed':['working','investigate'].includes(action)?'In Progress':value;
    nextStatus=status;
    patch.releaseStage=null;
    const statuses=['Open','In Progress','Closed'].map(name=>supportTags[name]);
    const tags=[...thread.applied_tags.filter(id=>!statuses.includes(id)),supportTags[status]];
    if(tags.length>5)return result('Remove a forum tag to make room for the status.');
    const update={applied_tags:tags,...(reopening&&thread.thread_metadata?.archived?{archived:false}:{})};
    await discordTags(env,'/channels/'+channel,{...update,...rename}).catch(error=>{
      if(!rename.name)throw error;
      console.warn('Report rename failed',channel,error.message);
      return discordTags(env,'/channels/'+channel,update);
    });
    message=action==='investigate'?'Staff are investigating this report again.':action==='fulfilled'?'The reporter marked this request fulfilled.':action==='working'?'<@'+actor+'> is working on this report.':'Status changed to '+status+'.';
  }else if(action==='testing'||action==='awaiting'){
    if(rename.name && rename.name!==thread.name)
      await discordTags(env,'/channels/'+channel,rename).catch(error=>console.warn('Report rename failed',channel,error.message));
    patch.releaseStage=action==='testing'?'Ready for testing':'Awaiting deploy';
    if(b.build)patch.build=b.build;
    if(b.commit)patch.commit=b.commit;
    message=action==='testing'?'<@'+user+'>':'';
  }else if(action==='question')message='<@'+user+'>';
  else if(action==='feedback')message='Feedback from <@'+actor+'>\n'+value;
  else if(action==='note')message='Additional report from <@'+actor+'>\n'+value;
  else return result('Unknown action.');
  if(Object.keys(patch).length)await storage.transaction(async tx=>tx.put(key,{...await tx.get(key),...patch}));
  const payload={content:message,nonce:b.interaction,enforce_nonce:true,
    allowed_mentions:{parse:[],users:['testing','question'].includes(action)?[user]:action==='assign'?[value]:[]}};
  if(action==='awaiting'||action==='testing'||action==='question'){
    const fix=[];
    if(action!=='question'&&!b.appTesting){
      const build=patch.build||record.build, commit=patch.commit||record.commit;
      if(build)fix.push('**App build:** '+build);
      if(commit)fix.push('[View commit]('+commit+')');
    }
    const heading=action==='awaiting'?'Awaiting deploy':action==='question'?'Staff need more information':
      b.appTesting?'Test the latest app beta':'Waiting for user testing';
    const sections=[];
    const section=text=>sections.push({type:14,divider:true,spacing:1},{type:10,content:text});
    if(value?.trim())section('**Message from <@'+actor+'>**\n'+value);
    if(action==='awaiting'){
      section(['A fix is waiting for release. Staff will ask you to test when it is available.',...fix].join('\n'));
    }else if(b.appTesting){
      const appSteps=platform==='android' ? [
        '1. Join the [Galaxy Android beta group](https://groups.google.com/g/galaxy-starpilot-android-beta) with the Google account you use for Google Play.',
        '2. Open [Google Play testing](https://play.google.com/apps/testing/com.starpilot.galaxy) and choose **Become a tester**. Install or update Galaxy in Google Play.'
      ] : [
        '1. Open the [public StarPilot TestFlight link](https://testflight.apple.com/join/nfUDuEm4) on your iPhone. Install TestFlight if prompted, then join the beta.',
        '2. In TestFlight, open StarPilot and tap **Update** or **Install**. If it says **Open**, launch the offered build.'
      ];
      const logs=platform==='android'?'Connections → Debugging options → Report a problem':'Settings → Logs & support → Report a problem on Discord';
      section([...appSteps,'3. Try the issue again.'].join('\n'));
      section('If it still happens, immediately open **'+logs+'** in the phone app and send fresh app logs to **this existing ticket**.\nIf it works, choose **My request is fulfilled** below.');
    }else{
      section([...(b.commaTesting?[updateComma]:[]),...fix,'Choose **Give feedback** to share your results, or **My request is fulfilled** to close the report.'].join('\n'));
    }
    delete payload.content;
    const controls=action==='awaiting'?caseButtons(user,platform):[reporterButtons(user,platform,channel)];
    Object.assign(payload,supportCard(message,'**'+heading+'**',controls,sections,state?.color));
  }else if(action==='feedback'||action==='note'){
    delete payload.content;
    Object.assign(payload,supportCard('',message,caseButtons(user,platform)));
  }
  if(nextStatus){
    delete payload.content;
    const controls=nextStatus==='Closed'?[row({type:2,style:2,label:'Staff Actions',custom_id:'case:'+user+':'+platform+':menu:'+channel})]:caseButtons(user,platform);
    Object.assign(payload,supportCard('','**'+nextStatus+'**\n'+message,controls,[],state.color));
  }
  const post=await botPost(env,channel,payload);
  if(nextStatus==='Closed'){
    let followNotice='';
    if(action==='status' && /^\d{1,20}$/.test(actor)){
      try{
        const membership=await fetch('https://discord.com/api/v10/channels/'+channel+'/thread-members/'+actor,{
          method:'DELETE',headers:{Authorization:'Bot '+env.DISCORD_BOT_TOKEN},redirect:'manual',signal:AbortSignal.timeout(5000)
        });
        if(!membership.ok && membership.status!==404)followNotice=' Discord could not unfollow you.';
      }catch{followNotice=' Discord could not confirm that you unfollowed.';}
    }
    try{await discordTags(env,'/channels/'+channel,{archived:true});}
    catch{return result('Tagged Closed, but archiving failed. Check Manage Threads, then choose Closed again.');}
    return result((post.ok?'Closed and archived. The original thread link still works.':'Closed and archived. Discord did not confirm the status card.')+followNotice);
  }
  return result(post.ok?'Updated this report.':'Could not confirm the update message. Refresh the thread.');
}

async function changeReportType(storage,env,b,record,thread){
  const {channel,user,actor,value}=b;
  if(value==='driving')return 'StarBot handles driving reports. Run `/review-for-driving` in this ticket to send it for review.';
  const from=record.platform===undefined?'ios':record.platform;
  const platform=['ios','android'].includes(value)?value:value==='starport'?'android':from;
  const reportKind={starport:'starport',controller:'controller'}[value]||'connection';
  const label=reportTypes[value][0];
  const tagID=v=>/^\d{17,20}$/.test(v||'')?v:null;
  const starport=tagID(env.STARPORT_FORUM_TAG_ID), controller=tagID(env.CONTROLLER_FORUM_TAG_ID);
  const plain=(thread.name||record.title||'').replace(/^(?:🟠|⚪|🟣|🔴|🟢|🔵)\ufe0f?\s+/u,'');
  const os=supportTags[platform==='ios'?'iOS':'Android'];
  const owned=[supportTags.iOS,supportTags.Android,starport,controller,...(/^Galaxy — /.test(plain)?[supportTags.Galaxy]:[])].filter(Boolean);
  const added={ios:[os],android:[os],galaxy:[os,supportTags.Galaxy],starport:[starport],controller:[controller]}[value].filter(Boolean);
  const tags=[...new Set([...thread.applied_tags.filter(t=>!owned.includes(t)),...added])];
  if(tags.length>5)return 'Discord allows five tags. Remove a topic first.';
  const title=(reportTypes[value][1]+' — '+plain.replace(typePrefix,'')).slice(0,98);
  const state=Object.values(ticketStates).find(item=>thread.name?.startsWith(item.circle));
  const name=state?ticketTitle(title,state):title;
  const sameTags=tags.length===thread.applied_tags.length&&tags.every(t=>thread.applied_tags.includes(t));
  if(name===thread.name&&sameTags&&platform===from&&reportKind===(record.reportKind||'connection'))return 'This report is already '+label+'.';
  await discordTags(env,'/channels/'+channel,{name,applied_tags:tags});
  await storage.transaction(async tx=>tx.put('thread:'+channel,{...await tx.get('thread:'+channel),platform,reportKind,title}));
  const link=new RegExp('^https://discord\\.com/channels/\\d+/'+channel+'/\\d+$');
  for(const [key,mapping] of await storage.list({prefix:'reference:'})){
    if(!link.test(mapping?.threadURL||''))continue;
    const reference=key.replace(/^reference:(?:android:)?/,'');
    if(platform!==from){
      await storage.put('reference:'+(platform==='android'?'android:':'')+reference,mapping);
      await storage.delete(key);
    }
    const entry={platform,userID:user,reference,title,assignee:record.assignee,priority:record.priority,duplicate:record.duplicate,reporter:record.reporter||'Discord user '+user,created:record.created,threadURL:mapping.threadURL,
      ...(mapping.botPublic&&{botPublic:true}),...(mapping.botPrivateURL&&{botPrivateURL:mapping.botPrivateURL})};
    try{await env.REPORTS.get(env.REPORTS.idFromName('dashboard:'+platform)).fetch('https://reports/dashboard-put',{method:'POST',body:JSON.stringify({platform,record:entry})});}
    catch{console.warn('Dashboard retype pending',channel);}
  }
  let warning='';
  if(platform!==from){
    try{
      const referrals=env.REPORTS.get(env.REPORTS.idFromName('driving-referral-review'));
      const saved=await referrals.fetch('https://reports/referrals/retype',{method:'POST',body:JSON.stringify({channel,reporter:user,platform})});
      if(!saved.ok)throw Error('HTTP '+saved.status);
    }catch{warning=' Use Staff Actions on the new card until the slash commands catch up.';}
    try{
      const path='/channels/'+channel+'/messages/'+channel;
      const opener=await discordTags(env,path);
      const before=JSON.stringify(opener.components||[]);
      const after=before.split('"case:'+user+':'+from+':').join('"case:'+user+':'+platform+':');
      if(opener.author?.bot&&!opener.webhook_id&&after!==before)await discordTags(env,path,{components:JSON.parse(after)});
    }catch{console.warn('Opener controls unchanged',channel);}
  }
  const maintainer=reportKind==='controller'?env.CONTROLLER_REPORT_MAINTAINER_ID:platform==='android'?env.ANDROID_REPORT_MAINTAINER_ID??env.REPORT_MAINTAINER_ID:env.REPORT_MAINTAINER_ID;
  const notify=/^\d{1,20}$/.test(maintainer||'')&&maintainer!==actor?maintainer:null;
  const card=supportCard(notify?'<@'+notify+'>':'','**Report type changed**\n<@'+actor+'> moved this report to **'+label+'**.',caseButtons(user,platform));
  const post=await botPost(env,channel,{...card,nonce:b.interaction,enforce_nonce:true,allowed_mentions:{parse:[],users:notify?[notify]:[]}});
  return (post.ok?'Moved this report to '+label+'.':'Moved to '+label+'. Discord did not confirm the notice card.')+warning;
}

export async function enableCaseControls(env) {
  const endpoint='https://starpilot-log-relay.nathan-g-hubbard.workers.dev/drive-interactions';
  const path='/applications/@me';
  let app=await discordTags(env,path);
  if(app.id!=='1574857862872703088'||app.verify_key!==env.DISCORD_PUBLIC_KEY)throw Error('Check the Companion-Bot application and verification key.');
  if(app.interactions_endpoint_url===endpoint)return;
  if(app.interactions_endpoint_url)throw Error('Companion-Bot already uses another interactions endpoint.');
  app=await discordTags(env,path,{interactions_endpoint_url:endpoint});
  if(app.interactions_endpoint_url!==endpoint)throw Error('Discord has not confirmed the support controls endpoint.');
}
