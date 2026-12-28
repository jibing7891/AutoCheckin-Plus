package com.example.checkin;

import org.json.*;
import java.util.*;
import java.time.*;
import static com.example.checkin.CheckinClient.*;
import com.example.checkin.SiteHttp.Issue;

/** Bounded local history. Incomplete catalogs cannot replace the last known list. */
final class Monitor {
    final CheckinClient c;
    final AccountStore.Account a;
    Monitor(CheckinClient client){c=client;a=c.a;}
    static JSONObject state(String value){
        try{return new JSONObject(value);}catch(Exception empty){return new JSONObject();}
    }
    static int count(String raw){return state(raw).optInt("unread");}
    static String text(String raw){
        JSONObject s=state(raw);
        StringBuilder out=new StringBuilder(s.optString("error",""));
        if(s.has("at"))out.append("\n").append(s.optString("at").replace('T',' '));
        if(s.has("change"))out.append("\n").append(s.optString("change"));
        JSONArray items=s.optJSONArray("items");
        if(items!=null)for(int i=0;i<items.length();i++)out.append("\n\n").append(items.optString(i));
        return out.length()==0?"尚未检查":out.toString().trim();
    }
    static String markRead(String value) throws JSONException{return state(value).put("unread",0).toString();}
    static String update(String raw,String source,Set<String> current,boolean models) throws Exception{
        JSONObject state=state(raw);
        boolean first=!source.equals(state.optString("source"));
        LinkedHashSet<String> old=new LinkedHashSet<>();
        JSONArray previous=state.optJSONArray("items");
        if(!first && previous!=null)for(int i=0;i<previous.length();i++)old.add(previous.getString(i));
        Set<String> added=new LinkedHashSet<>(current), removed=new LinkedHashSet<>(old);
        added.removeAll(old);removed.removeAll(current);
        int delta=first?0:added.size()+(models?removed.size():0);
        if(first)state=new JSONObject();
        if(models && delta>0){
            state.put("change",(added.isEmpty()?"":"新增  "+String.join("、",added))+
                    (removed.isEmpty()?"":"\n移除  "+String.join("、",removed)));
        }
        LinkedHashSet<String> rows=new LinkedHashSet<>(current);
        if(!models)rows.addAll(old);
        JSONArray list=new JSONArray();
        for(String row:rows){if(!models && list.length()==100)break;list.put(row);}
        return state.put("at",LocalDateTime.now().withNano(0).toString()).put("items",list)
                .put("unread",state.optInt("unread")+delta).put("source",source).put("error","").toString();
    }
    private String clean(String s)throws Issue{
        for(String secret:new String[]{a.password,a.accessToken,a.modelKey,a.chatKey,a.sessionCookie}){
            if(!secret.isEmpty()&&s.contains(secret))throw new Issue("内容可能包含账号凭据，已停止展示");
        }
        return s.trim();
    }
    String announcements() throws Exception{
        Set<String> entries=new LinkedHashSet<>();
        boolean guest=c.base.equals("https://apifuli.com");
        String source=guest?"guestbook":c.detect();
        JSONArray items;
        if(source.equals("newapi")){
            JSONObject info=c.settings!=null?c.settings:c.optional("/api/status");
            items=info==null||!info.optBoolean("announcements_enabled",true)?null:info.optJSONArray("announcements");
            if(items==null)items=new JSONArray();
            try{
                Object notice=c.read("/api/notice").opt("data");
                if(notice instanceof String&&!((String)notice).trim().isEmpty())entries.add(clean("站点公告\n"+notice));
            }catch(Exception e){if(info==null)throw e;}
        }else{
            JSONObject body;
            if(guest)body=c.read(V1+"/guestbook?page=1&page_size=50");
            else if(source.equals("oneimg")){
                if(!a.apiUser.matches("[a-zA-Z0-9_-]+"))throw new Issue("请先刷新余额获取用户 ID");
                body=c.get(ONE+"/announcements/public?userId="+a.apiUser);
            }else body=c.get(source.equals("ninek")?"/api/announcements":V1+"/announcements");
            items=body.optJSONArray("data");
            if(items==null)items=data(body).getJSONArray("items");
        }
        for(int i=0;i<items.length()&&entries.size()<100;i++){
            JSONObject item=items.getJSONObject(i);
            if(guest&&!item.optBoolean("is_pinned"))continue;
            String body=item.optString("content",item.optString("message",item.optString("body","")));
            if(item.has("extra")&&!item.isNull("extra"))body+="\n"+item.optString("extra");
            if(body.trim().isEmpty())continue;
            String title=guest?"留言板置顶消息":item.optString("title",item.optString("type","站点公告"));
            entries.add(clean(title+"\n"+body.substring(0,Math.min(body.length(),4096))));
        }
        return update(a.news,source,entries,false);
    }
    private void add(Set<String> names,Object value)throws Exception{
        if(!(value instanceof String)||((String)value).length()>256||((String)value).trim().isEmpty()
                ||((String)value).matches("(?s).*\\p{Cntrl}.*"))throw new Issue("目录不完整，已保留原记录");
        names.add(clean((String)value));
    }
    private void collect(JSONArray items,String key,Set<String> names)throws Exception{
        for(int i=0;i<items.length();i++){
            Object item=items.get(i);
            add(names,item instanceof JSONObject?((JSONObject)item).get(key):item);
        }
    }
    private static void complete(JSONObject b)throws Issue{
        if(b.optBoolean("has_more")||b.optInt("next_page")>0)throw new Issue("分页目录未读全，保留原记录");
    }
    String catalog()throws Exception{
        Set<String> names=new TreeSet<>();
        String path="";
        if(a.modelKey.isEmpty()&&!Rules.gateway(a)){
            if(c.detect().equals("newapi")){
                JSONObject b;
                if(a.accessToken.isEmpty()&&a.sessionCookie.isEmpty())path="/api/pricing";
                else path="/api/user/models";
                try{b=path.equals("/api/pricing")?c.read(path):c.get(path);}
                catch(Issue e){if(!e.missing())throw e;path="/api/pricing";b=c.read(path);}
                complete(b);
                if(!b.optBoolean("success"))throw new Issue("获取模型失败");
                JSONArray list=b.optJSONArray("data");
                if(list==null){JSONObject d=data(b);complete(d);list=d.getJSONArray("models");}
                collect(list,"model_name",names);
            }else{
                JSONObject cfg=c.settings!=null?c.settings:c.optional(SETTINGS);
                if(cfg!=null && cfg.optBoolean("available_channels_enabled"))path=V1+"/channels/available";
                else if(cfg!=null && cfg.optBoolean("model_plaza_enabled"))path=V1+"/model-plaza";
                else if(cfg!=null && cfg.optBoolean("channel_monitor_enabled")&&cfg.optString("channel_monitor_mode","v1").equals("v1"))path=V1+"/channel-monitors";
                if(!path.isEmpty()){
                    JSONObject b=c.get(path);complete(b);
                    if(b.optJSONObject("data")!=null)complete(data(b));
                    if(path.endsWith("available")){
                        JSONArray channels=b.getJSONArray("data");
                        for(int i=0;i<channels.length();i++){
                            JSONArray ps=channels.getJSONObject(i).getJSONArray("platforms");
                            for(int j=0;j<ps.length();j++)collect(ps.getJSONObject(j).getJSONArray("supported_models"),"name",names);
                        }
                    }else if(path.endsWith("plaza")){
                        JSONArray groups=data(b).getJSONArray("groups");
                        for(int i=0;i<groups.length();i++)collect(groups.getJSONObject(i).getJSONArray("models"),"name",names);
                    }else{
                        JSONArray rows=data(b).getJSONArray("items");
                        for(int i=0;i<rows.length();i++){
                            add(names,rows.getJSONObject(i).get("primary_model"));
                            collect(rows.getJSONObject(i).getJSONArray("extra_models"),"model",names);
                        }
                    }
                }
            }
        }
        if(path.isEmpty()){
            path=(c.base.equals(Rules.NINE)?"/api/v1":"/v1")+"/models";
            String key=Rules.gateway(a)&&a.modelKey.isEmpty()?a.chatKey:a.modelKey;
            Map<String,String> h=key.isEmpty()?Collections.emptyMap():Collections.singletonMap("Authorization","Bearer "+key);
            JSONObject b=accepted(c.http.send(c.base,path,false,null,h).body);
            complete(b);collect(b.getJSONArray("data"),"id",names);
        }
        if(names.isEmpty())throw new Issue("没有可确认的目录，请配置模型 Key");
        return update(a.models,path,names,true);
    }
    String renewal()throws Exception{
        if(!c.base.equals(Rules.ZX))throw new Issue("仅适用于 12ZX 官网");
        JSONObject summary=data(c.get("/api/user/self/public-quota/summary"));
        JSONArray tokens=c.get("/api/token").getJSONArray("data");
        long now=Instant.now().getEpochSecond(),limit=now+18*3600;
        long until=summary.getLong("nearest_expiry_at");
        double balance=summary.getDouble("balance")/500000;
        boolean due=!summary.getBoolean("quota_renew_locked")&&balance>0&&until>now&&until<=limit;
        boolean locked=summary.getBoolean("key_renew_locked");
        StringBuilder details=new StringBuilder();
        int count=0;
        Set<Long> ids=new HashSet<>();
        String owner=a.apiUser;
        for(int i=0;i<tokens.length();i++){
            JSONObject t=tokens.getJSONObject(i);
            long id=t.getLong("id"), expiry=t.getLong("expired_time");
            if(owner.isEmpty())owner=String.valueOf(t.getLong("user_id"));
            if(!ids.add(id)||!owner.equals(String.valueOf(t.getLong("user_id"))))throw new Issue("令牌与账号不符");
            int status=t.getInt("status");
            boolean renew=!locked&&(status==1||status==3)&&(t.getBoolean("unlimited_quota")||t.getDouble("remain_quota")>0);
            boolean soon=renew&&expiry>=0&&expiry<=limit;
            if(soon)count++;
            details.append("\n令牌 #").append(id).append(" · ").append(expiry<0?"长期":date(expiry))
                    .append(soon?" · 需续期":renew?"":" · 不可续期");
        }
        return (due||count>0?"需关注":"已检查")+" · "+count+" 个令牌需续期\n公益余额 "+balance+" · 24 小时内到期 "+
                summary.getDouble("expiring_quota_24h")/500000+(until>0?"\n最近到期 "+date(until):"")+details;
    }
    private String date(long seconds){return Instant.ofEpochSecond(seconds).atZone(ZoneId.systemDefault()).toLocalDateTime().toString().replace('T',' ');}
}
