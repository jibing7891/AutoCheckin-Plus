package com.example.checkin;

import java.time.*;
import java.util.*;
import org.json.*;
import com.example.checkin.AccountStore.Account;
import com.example.checkin.SiteHttp.Issue;

/** Mirrors panel/chatflows.py. Only these two origins accept the separate model key. */
final class RelayRequests {
    private final SiteHttp http;
    private final Account a;
    private final String prefix;
    RelayRequests(Account a, SiteHttp http){
        if(!Rules.gateway(a))throw new IllegalArgumentException("仅支持 Chatflows 和 NineK");
        this.a=a; this.http=http;
        prefix=a.baseUrl.equals(Rules.NINE)?"/api/v1":"/v1";
    }
    static boolean due(Account a,OffsetDateTime now){
        if(!a.enabled||!Rules.gateway(a)||!a.chatRequestEnabled||a.chatKey.isEmpty()
                ||a.chatRequestPrompt.isEmpty()||a.chatRequestModel.isEmpty())return false;
        try{return !OffsetDateTime.parse(a.chatRequestNextAt).isAfter(now);}
        catch(DateTimeException invalid){return false;}
    }
    private JSONObject request(String key,String path,JSONObject body)throws Exception{
        if(!key.matches("[!-~]{1,1024}")||key.equals(a.accessToken))
            throw new Issue("请填写模型调用密钥，不能使用登录令牌");
        return CheckinClient.accepted(http.send(a.baseUrl,prefix+path,body!=null,body,
                Collections.singletonMap("Authorization","Bearer "+key)).body);
    }
    List<String> models(String key)throws Exception{
        JSONObject b=request(key,"/models",null);
        JSONArray items=b.getJSONArray("data");
        if(b.optBoolean("has_more")||b.optInt("next_page")>0||items.length()==0)
            throw new Issue("未获取完整的可用模型列表");
        Set<String> names=new LinkedHashSet<>();
        for(int i=0;i<items.length();i++){
            Object id=items.getJSONObject(i).opt("id");
            if(!(id instanceof String)||!((String)id).matches("[^\\p{Cntrl}]{1,256}")||
                    ((String)id).trim().isEmpty()||((String)id).contains(key))throw new Issue("模型名称无效");
            names.add(((String)id).trim());
        }
        return new ArrayList<>(names);
    }
    static boolean answered(JSONObject b){
        if(!b.optString("status","completed").equals("completed"))return false;
        if(nonempty(b,"output_text"))return true;
        JSONArray rows=b.optJSONArray("output");
        if(rows!=null)for(int i=0;i<rows.length();i++){
            JSONObject m=rows.optJSONObject(i);
            if(m==null||!"message".equals(m.optString("type"))||!"assistant".equals(m.optString("role","assistant")))continue;
            JSONArray content=m.optJSONArray("content");
            if(content!=null)for(int j=0;j<content.length();j++){
                JSONObject part=content.optJSONObject(j);
                if(nonempty(part,"text")||nonempty(part,"refusal"))return true;
            }
        }
        return false;
    }
    private static boolean nonempty(JSONObject object,String key){
        return object!=null&&object.opt(key) instanceof String&&!object.optString(key).trim().isEmpty();
    }
    private void send(String model)throws Exception{
        JSONObject b=request(a.chatKey,"/responses",new JSONObject().put("model",model)
                .put("input",a.chatRequestPrompt).put("stream",false));
        if(!answered(b))throw new Issue("未收到有效模型回答");
    }
    String execute()throws Exception{
        try{send(a.chatRequestModel);return "已收到回答 · "+a.chatRequestModel;}
        catch(Issue e){
            if(e.status==401||e.status==403||e.status==429||e.status>=300&&e.status<400)throw e;
            for(String backup:models(a.chatKey)){
                if(backup.equals(a.chatRequestModel))continue;
                send(backup);return "备用模型已回答 · "+backup;
            }
            throw e;
        }
    }
}
