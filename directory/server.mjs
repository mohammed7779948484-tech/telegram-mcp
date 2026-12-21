import http from 'node:http';
import {createHash} from 'node:crypto';

const {BOT_TOKEN, OWNER_ID, SOURCE_ID, RENDER_EXTERNAL_URL, PORT} = process.env;
const secret = createHash('sha256').update('directory:' + BOT_TOKEN).digest('hex');
const sections = JSON.parse(process.env.SECTIONS);
const seen = new Set();

async function telegram(method, data) {
  const res = await fetch('https://api.telegram.org/bot' + BOT_TOKEN + '/' + method, {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify(data), signal: AbortSignal.timeout(9000)
  });
  const result = await res.json();
  if (!result.ok) throw new Error(method + ' ' + result.error_code);
  return result.result;
}
function keyboard(index) {
  const rows = [];
  if (index === -1) {
    for (let i=0; i<sections.length; i+=2) {
      rows.push(sections.slice(i,i+2).map(([text], offset) => ({text, callback_data:String(i+offset)})));
    }
  } else {
    const buttons = [];
    if (index > 0) buttons.push({text:'السابق',callback_data:String(index-1)});
    buttons.push({text:'القائمة الرئيسية',callback_data:'home'});
    if (index+1 < sections.length) buttons.push({text:'التالي',callback_data:String(index+1)});
    rows.push(buttons);
  }
  rows.push([{text:'فتح السجل الخاص',url:'https://t.me/c/' + SOURCE_ID.slice(4) + '/' + process.env.INDEX_ID}]);
  return {inline_keyboard:rows};
}
async function handle(update) {
  const query = update.callback_query;
  const message = query?.message || update.message;
  if (message?.chat.type !== 'private' || String(message.chat.id) !== OWNER_ID ||
      String((query || message).from.id) !== OWNER_ID) return;
  if (query) await telegram('answerCallbackQuery',{callback_query_id:query.id}).catch(()=>{});
  const index = !query || query.data === 'home' ? -1 : Number(query.data);
  if (!Number.isInteger(index) || index < -1 || index >= sections.length) return;
  const options = {chat_id:OWNER_ID, reply_markup:keyboard(index)};
  if (index < 0) {
    await telegram('sendMessage',{...options,text:'تاورنق | دليل مجتمعات الرياض\nاختر قسمًا لعرض المصادر والوصف وروابط الانضمام.'});
  } else {
    await telegram('copyMessage',{...options,from_chat_id:SOURCE_ID,message_id:sections[index][1]});
  }
  if (query) await telegram('deleteMessage',{chat_id:OWNER_ID,message_id:message.message_id}).catch(()=>{});
}
const server = http.createServer(async (req,res)=>{
  if (req.url === '/health') return res.end('ok');
  if (req.method !== 'POST' || req.url !== '/updates' || req.headers['x-telegram-bot-api-secret-token'] !== secret) {
    res.writeHead(404).end();
    return;
  }
  let update;
  try {
    let raw = '';
    req.setEncoding('utf8');
    for await (const chunk of req) raw += chunk.toString();
    update = JSON.parse(raw);
    if (seen.has(update.update_id)) return res.end('ok');
    seen.add(update.update_id);
    if (seen.size > 1000) seen.delete(seen.values().next().value);
    await handle(update);
    res.end('ok');
  } catch (error) {
    seen.delete(update?.update_id);
    console.error('Directory update failed',error.name);
    res.writeHead(503).end();
  }
});
async function register() {
  try {
    await telegram('setWebhook',{url:RENDER_EXTERNAL_URL+'/updates',secret_token:secret,allowed_updates:['message','callback_query']});
    console.log('Directory webhook ready');
  } catch {
    console.error('Webhook registration failed');
    setTimeout(register,15000);
  }
}
server.listen(Number(PORT||10000),'0.0.0.0',register);
