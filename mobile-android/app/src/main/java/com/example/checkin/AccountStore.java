package com.example.checkin;

import android.content.Context;
import android.content.SharedPreferences;
import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;

/** Local account database. Public metadata is kept in preferences and credentials are kept
 * in the Android Keystore-backed SecretStore. */
public final class AccountStore {
    public static final class Account {
        public long id, revision;
        public String backend = "auto";
        public String modelKey = "", chatKey = "", lassoDay = "", forumDay = "";
        public boolean renewalEnabled=true;
        public String news="{}", models="{}";
        public String successDay = "";
        public String balanceStatus = "";
        public String chatStatus = "";
        public String potRound = "";
        public String drawDay = "";
        public String featureStatus = "";
        public String monitorAt = "";
        public String renewalAt = "";
        public String renewalInfo = "";
        public String name = "";
        public String baseUrl = "";
        public String loginMethod = "password";
        public String mechanism = "auto";
        public boolean autoRecover;
        public String username = "";
        public String password = "";
        public String accessToken = "";
        public String apiUser = "";
        public String sessionCookie = "";
        public String checkinAfter = "";
        public String avatarColor = "";
        public String avatarShape = "";
        public boolean enabled = true;
        public boolean luckyForumEnabled;
        public String luckyForumTitle = "";
        public String luckyForumContent = "";
        public boolean luckyAutoDrawEnabled;
        public String luckyTimezone = "Asia/Shanghai";
        public boolean lunaPotEnabled;
        public boolean lunaLassoEnabled;
        public boolean chatRequestEnabled;
        public String chatRequestModel = "";
        public String chatRequestPrompt = "";
        public int chatFailures;
        public String chatRequestNextAt = "";
        public String lastStatus = "未运行";
        public String lastError = "";
        public String lastRunAt = "";
        public Boolean lastSuccess;
        public Boolean lastCheckedIn;
        public Double quota;
        public Double quotaBefore;
        public Double quotaGain;
        public int failures;
        public String lastCheckinUnavailable = "";
    }

    private final SharedPreferences prefs;
    private final SecretStore secrets;
    public AccountStore(Context context) {
        prefs = context.getSharedPreferences("accounts", Context.MODE_PRIVATE);
        synchronized(AccountStore.class){secrets = new SecretStore(context);}
    }

    public List<Account> list() {
        synchronized (AccountStore.class) {return snapshot();}
    }

    Account find(long id) {
        synchronized(AccountStore.class){
            try{
                JSONArray rows=rows();
                for(int i=0;i<rows.length();i++){
                    JSONObject row=rows.getJSONObject(i);
                    if(row.getLong("id")==id)return read(row,new HashMap<>());
                }
                return null;
            }catch(Exception e){throw new IllegalStateException("本机账号读取失败，已保留数据",e);}
        }
    }

    private List<Account> snapshot() {
        List<Account> result = new ArrayList<>();
        try {
            JSONArray array = new JSONArray(prefs.getString("items", "[]"));
            HashMap<String,String> feeds=new HashMap<>();
            for (int i = 0; i < array.length(); i++) result.add(read(array.getJSONObject(i),feeds));
        } catch (Exception e) {throw new IllegalStateException("本机账号读取失败，已保留数据",e);}
        return result;
    }

    private Account read(JSONObject item,HashMap<String,String> feeds) throws Exception {
        Account a = new Account();
        a.id = item.optLong("id");
        a.name = item.optString("name", "");
        a.baseUrl = item.optString("baseUrl", "");
        a.loginMethod = item.optString("loginMethod", "password");
        a.mechanism = item.optString("mechanism", "auto");
        a.autoRecover = item.optBoolean("autoRecover", false);
        a.checkinAfter = item.optString("checkinAfter", "");
        a.avatarColor = item.optString("avatarColor", "");
        a.avatarShape = item.optString("avatarShape", "");
        a.enabled = item.optBoolean("enabled", true);
        a.luckyForumEnabled = item.optBoolean("luckyForumEnabled", false);
        a.luckyForumTitle = item.optString("luckyForumTitle", "");
        a.luckyForumContent = item.optString("luckyForumContent", "");
        a.luckyAutoDrawEnabled = item.optBoolean("luckyAutoDrawEnabled", false);
        a.luckyTimezone = item.optString("luckyTimezone", "Asia/Shanghai");
        a.lunaPotEnabled = item.optBoolean("lunaPotEnabled", false);
        a.lunaLassoEnabled = item.optBoolean("lunaLassoEnabled", false);
        a.chatRequestEnabled = item.optBoolean("chatRequestEnabled", false);
        a.chatRequestModel = item.optString("chatRequestModel", "");
        a.chatFailures=item.optInt("chatFailures");
        a.chatRequestNextAt = item.optString("chatRequestNextAt", "");
        a.lastStatus = item.optString("lastStatus", "未运行");
        a.lastError = item.optString("lastError", "");
        a.lastRunAt = item.optString("lastRunAt", "");
        a.lastCheckinUnavailable = item.optString("lastCheckinUnavailable", "");
        a.failures = item.optInt("failures", 0);
        if (item.has("lastSuccess") && !item.isNull("lastSuccess")) a.lastSuccess = item.optBoolean("lastSuccess");
        if (item.has("lastCheckedIn") && !item.isNull("lastCheckedIn")) a.lastCheckedIn = item.optBoolean("lastCheckedIn");
        if (item.has("quota") && !item.isNull("quota")) a.quota = item.optDouble("quota");
        if (item.has("quotaBefore") && !item.isNull("quotaBefore")) a.quotaBefore = item.optDouble("quotaBefore");
        if (item.has("quotaGain") && !item.isNull("quotaGain")) a.quotaGain = item.optDouble("quotaGain");
        JSONObject secret = new JSONObject(secrets.get(a.id, item.has("sealed") ? item.getString("sealed") : null));
        a.revision=item.optLong("revision");
        a.backend=item.optString("backend",a.backend);
        a.chatKey=secret.optString("chatKey");
        a.chatRequestPrompt=secret.optString("chatRequestPrompt",item.optString("chatRequestPrompt",Rules.defaultPrompt(a)));
        a.forumDay=item.optString("forumDay");
        a.lassoDay=item.optString("lassoDay");
        a.renewalEnabled=item.optBoolean("renewalEnabled",true);
        String feed=prefs.getString("news:"+a.baseUrl,null);
        a.news=feed==null?secret.optString("news","{}"):
                feeds.computeIfAbsent(a.baseUrl,url->secrets.get(a.id,feed));
        a.models=secret.optString("models","{}");
        a.modelKey=secret.optString("modelKey",a.modelKey);
        a.successDay=item.optString("successDay",a.successDay);
        a.balanceStatus=item.optString("balanceStatus",a.balanceStatus);
        a.chatStatus=item.optString("chatStatus",a.chatStatus);
        a.potRound=item.optString("potRound",a.potRound);
        a.drawDay=item.optString("drawDay",a.drawDay);
        a.featureStatus=item.optString("featureStatus",a.featureStatus);
        a.monitorAt=item.optString("monitorAt",a.monitorAt);
        a.renewalAt=item.optString("renewalAt",a.renewalAt);
        a.renewalInfo=item.optString("renewalInfo",a.renewalInfo);
        a.username = secret.optString("username", "");
        a.password = secret.optString("password", "");
        a.accessToken = secret.optString("accessToken", "");
        a.apiUser = secret.optString("apiUser", "");
        a.sessionCookie = secret.optString("sessionCookie", "");
        return a;
    }


    boolean save(Account account) {
        return save(account,null);
    }

    // Compare the shared feed too. Two accounts on this site have independent revisions.
    boolean save(Account account,String previousNews) {
        synchronized (AccountStore.class) {
            try {
                JSONArray rows = rows();
                for(int i=0;i<rows.length();i++){
                    JSONObject item = rows.getJSONObject(i);
                    if(item.getLong("id")!=account.id) continue;
                    if(item.optLong("revision")!=account.revision) return false;
                    String oldSite=item.getString("baseUrl");
                    SharedPreferences.Editor edit=prefs.edit();
                    if(previousNews!=null){
                        if(!oldSite.equals(account.baseUrl)||!read(item,new HashMap<>()).news.equals(previousNews))return false;
                        edit.putString("news:"+account.baseUrl,secrets.encrypt(account.news));
                    }
                    rows.put(i,encode(account));
                    if(!oldSite.equals(account.baseUrl))forgetUnusedFeed(edit,rows,oldSite);
                    if(!edit.putString("items",rows.toString()).commit())throw new IllegalStateException();
                    account.revision++;
                    secrets.remove(account.id);
                    return true;
                }
                return false; // A deleted account must never be re-created by a late callback.
            } catch(Exception e){throw new IllegalStateException("保存失败",e);}
        }
    }

    void insert(List<Account> accounts) {
        synchronized(AccountStore.class) {
            try {
                JSONArray rows=rows();
                long id=Math.max(System.currentTimeMillis(),prefs.getLong("sequence",0)+1);
                for(int i=0;i<rows.length();i++) id=Math.max(id,rows.getJSONObject(i).getLong("id")+1);
                for(Account a:accounts){a.id=id++;rows.put(encode(a));}
                if(!prefs.edit().putString("items",rows.toString()).putLong("sequence",id).commit())
                    throw new IllegalStateException();
                for(Account a:accounts) a.revision++;
            } catch(Exception e) {throw new IllegalStateException("添加账号失败",e);}
        }
    }

    private JSONArray rows() throws Exception {return new JSONArray(prefs.getString("items","[]"));}
    private void forgetUnusedFeed(SharedPreferences.Editor edit,JSONArray rows,String url)throws Exception{
        for(int i=0;i<rows.length();i++)if(rows.getJSONObject(i).getString("baseUrl").equals(url))return;
        edit.remove("news:"+url);
    }
    private void write(JSONArray rows) {
        if(!prefs.edit().putString("items",rows.toString()).commit()) throw new IllegalStateException("无法写入存储");
    }

    void remove(HashSet<Long> ids) {
        synchronized(AccountStore.class){
            try {
                JSONArray rows=rows(), next=new JSONArray();
                HashSet<String> removedSites=new HashSet<>();
                for(int i=0;i<rows.length();i++){
                    JSONObject row=rows.getJSONObject(i);
                    if(!ids.contains(row.getLong("id")))next.put(row);
                    else removedSites.add(row.getString("baseUrl"));
                }
                SharedPreferences.Editor edit=prefs.edit();
                for(String site:removedSites)forgetUnusedFeed(edit,next,site);
                if(!edit.putString("items",next.toString()).commit())throw new IllegalStateException();
                for(long id:ids) secrets.remove(id);
            } catch(Exception e){throw new IllegalStateException("移除失败",e);}
        }
    }

    void swap(long id,long other){
        synchronized(AccountStore.class){
            try {
                JSONArray arr=rows();
                for(int i=0;i<arr.length();i++){
                    if(arr.getJSONObject(i).getLong("id")!=id) continue;
                    for(int j=0;j<arr.length();j++)if(arr.getJSONObject(j).getLong("id")==other){
                        Object temp=arr.get(j);
                        arr.put(j,arr.get(i)); arr.put(i,temp); write(arr);
                    }
                    return;
                }
            } catch(Exception ex){throw new IllegalStateException("排序失败",ex);}
        }
    }

    private JSONObject encode(Account a) throws Exception {
        JSONObject secret = new JSONObject().put("username",a.username).put("password",a.password)
                .put("accessToken",a.accessToken).put("apiUser",a.apiUser)
                .put("sessionCookie",a.sessionCookie).put("modelKey",a.modelKey)
                .put("models",a.models).put("news",a.news).put("chatKey",a.chatKey)
                .put("chatRequestPrompt",a.chatRequestPrompt.isEmpty()?Rules.defaultPrompt(a):a.chatRequestPrompt);
        return new JSONObject().put("sealed",secrets.encrypt(secret.toString())).put("revision",a.revision+1)
                .put("backend",a.backend).put("lassoDay",a.lassoDay).put("forumDay",a.forumDay)
                .put("renewalEnabled",a.renewalEnabled)
                .put("successDay",a.successDay)
                .put("balanceStatus",a.balanceStatus)
                .put("chatStatus",a.chatStatus)
                .put("potRound",a.potRound)
                .put("drawDay",a.drawDay)
                .put("featureStatus",a.featureStatus)
                .put("monitorAt",a.monitorAt)
                .put("renewalAt",a.renewalAt)
                .put("renewalInfo",a.renewalInfo)
                .put("id", a.id).put("name", a.name).put("baseUrl", a.baseUrl)
                .put("loginMethod", a.loginMethod).put("mechanism", a.mechanism)
                .put("autoRecover", a.autoRecover).put("checkinAfter", a.checkinAfter)
                .put("avatarColor", a.avatarColor).put("avatarShape", a.avatarShape)
                .put("enabled", a.enabled)
                .put("luckyForumEnabled", a.luckyForumEnabled).put("luckyForumTitle", a.luckyForumTitle)
                .put("luckyForumContent", a.luckyForumContent).put("luckyAutoDrawEnabled", a.luckyAutoDrawEnabled)
                .put("luckyTimezone", a.luckyTimezone).put("lunaPotEnabled", a.lunaPotEnabled)
                .put("lunaLassoEnabled", a.lunaLassoEnabled)
                .put("chatRequestEnabled", a.chatRequestEnabled).put("chatRequestModel", a.chatRequestModel)
                .put("chatFailures",a.chatFailures).put("chatRequestNextAt", a.chatRequestNextAt)
                .put("lastStatus", a.lastStatus).put("lastError", a.lastError).put("lastRunAt", a.lastRunAt)
                .put("lastSuccess", a.lastSuccess == null ? JSONObject.NULL : a.lastSuccess)
                .put("lastCheckedIn", a.lastCheckedIn == null ? JSONObject.NULL : a.lastCheckedIn)
                .put("lastCheckinUnavailable", a.lastCheckinUnavailable).put("failures", a.failures)
                .put("quota", a.quota == null ? JSONObject.NULL : a.quota)
                .put("quotaBefore", a.quotaBefore == null ? JSONObject.NULL : a.quotaBefore)
                .put("quotaGain", a.quotaGain == null ? JSONObject.NULL : a.quotaGain);
    }

}
