package com.example.checkin;

import org.json.JSONObject;
import java.time.*;
import java.util.*;
import com.example.checkin.AccountStore.Account;
import com.example.checkin.SiteHttp.Issue;

final class CheckinClient {
    static final String ONE="/api/backend/api", V1="/api/v1", SETTINGS=V1+"/settings/public";
    static final String[] CLAIMS={"/api/user/sota-agent-checkin","/api/user/checkin",
            "/api/user/check_in","/api/user/sign_in","/api/user/clock_in"};
    final SiteHttp http;
    final Account a;
    final String base;
    String backend;
    double scale=500000;
    JSONObject settings,login;
    boolean attemptedLogin;

    CheckinClient(Account account,SiteHttp transport){
        a=account; http=transport; base=Rules.origin(a.baseUrl);
    }

    static JSONObject accepted(JSONObject b) throws Issue {
        int code=b.optInt("code",-1);
        if(b.has("code") && code!=0 && code!=200 || b.has("success") && !Boolean.TRUE.equals(b.opt("success"))
                || !b.isNull("error") && !Boolean.FALSE.equals(b.opt("error")) && !"".equals(b.opt("error")))
            throw new Issue(code,code==401?"登录状态已失效":"站点拒绝了本次操作，请检查登录状态和站点限制");
        return b;
    }
    static JSONObject data(JSONObject b) throws Exception {
        return accepted(b).getJSONObject("data");
    }
    JSONObject read(String path) throws Exception {
        return accepted(http.send(base,path,false,null,Collections.emptyMap()).body);
    }
    JSONObject optional(String path) throws Exception {
        try {return data(read(path));}
        catch(Issue e){if(e.status==429 || e.status>=500) throw e; return null;}
        catch(org.json.JSONException invalid){return null;}
    }
    String detect() throws Exception {
        if(backend!=null) return backend;
        if(base.equals(Rules.NINE)) return backend="ninek";
        if(base.equals(Rules.LUNA)||base.equals("https://free.hiyo.top")) return backend="dashboard";
        if(base.equals(Rules.ONE)) return backend="oneimg";
        if(!a.backend.equals("auto") && !a.backend.equals("newapi")) return backend=a.backend;
        JSONObject config=optional("/api/status");
        if(config!=null || a.backend.equals("newapi") || base.equals(Rules.ZX)){
            if(config!=null) {
                double value=config.optDouble("quota_per_unit",0);
                if(value>0 && Double.isFinite(value)) scale=value;
                settings=config;
            }
            return backend="newapi";
        }
        settings=optional(SETTINGS);
        if(settings==null) throw new Issue("无法识别站点，请在编辑账号中选择接口类型");
        org.json.JSONArray menu=settings.optJSONArray("custom_menu_items");
        if(menu!=null) for(int i=0;i<menu.length();i++){
            JSONObject item=menu.optJSONObject(i);
            if(item==null)continue;
            if("claim".equals(item.optString("id")) && (base+"/claim/").equals(item.optString("url")))return backend="claim";
            if("perks".equals(item.optString("id")) && base.equals("https://jarvisai.to")
                    && (base+"/perks/").equals(item.optString("url")))return backend="jarvis";
        }
        if(base.equals("https://apikey.casa")) return backend="redeem";
        for(String kind:new String[]{"sub2api","calendar","redeem","dashboard"}){
            try {if(read(path(kind,false)).optJSONObject("data")!=null)return backend=kind;}
            catch(Issue e){
                if(e.status==401)return backend=kind;
                if(!e.missing())throw e;
            }
        }
        return backend="sub2api";
    }
    String path(String kind,boolean post) {
        switch(kind) {
            case "ninek":return "/api/user/check-in";
            case "oneimg":return ONE+"/checkins"+(post?"":"/status");
            case "claim":return post?"/claim/api/daily":"/claim/api/status";
            case "jarvis":return post?"/perks/api/checkin":"/perks/api/status";
            case "calendar":return "/api/checkin"+(post?"":"/status");
            case "redeem":return V1+"/redeem/checkin"+(post?"":"?month="+YearMonth.now(Rules.CHINA)+"&page=1&page_size=20");
            case "dashboard":
                if(base.equals("https://free.hiyo.top"))return V1+"/checkin";
                return V1+"/user/checkin"+(!post && base.equals(Rules.LUNA)?"?timezone=Asia%2FShanghai":"");
            default:return V1+"/check-in"+(post?"":"/status");
        }
    }
    private boolean isNew(){return "newapi".equals(backend);}
    private void login() throws Exception {
        if(attemptedLogin || (!a.loginMethod.equals("password") && !a.autoRecover)
                || a.username.isEmpty() || a.password.isEmpty())throw new Issue(401,"请更新登录凭据");
        attemptedLogin=true;
        String route;
        JSONObject payload=new JSONObject().put("password",a.password);
        switch(detect()){
            case "newapi":route="/api/user/login"; payload.put("username",a.username);break;
            case "oneimg":route=ONE+"/users/login";payload.put("email",a.username);break;
            case "ninek":route="/api/auth/login";payload.put("account",a.username).put("username",a.username);break;
            default:
                if(settings==null) settings=data(read(SETTINGS));
                if(!Boolean.FALSE.equals(settings.opt("turnstile_enabled")) || settings.optBoolean("login_agreement_enabled"))
                    throw new Issue("需要在官网完成登录验证或确认协议");
                route=V1+"/auth/login";payload.put("email",a.username).put("turnstile_token","");
        }
        SiteHttp.Reply r=http.send(base,route,true,payload,Collections.emptyMap());
        JSONObject result=data(r.body);
        if(isNew() && !r.body.optBoolean("success")) throw new Issue("登录未确认");
        JSONObject user=result.optJSONObject("user");
        if(user!=null && user.has("email") && a.username.contains("@") &&
                !a.username.equalsIgnoreCase(user.optString("email"))) throw new Issue("登录身份与账号不匹配");
        String token=result.optString("access_token",result.optString("token",""));
        String cookie=isNew()?r.cookie:"";
        if(token.isEmpty() && cookie.isEmpty()) throw new Issue("登录未返回凭据，请检查是否需要额外验证");
        a.accessToken=token; a.sessionCookie=cookie;
        a.apiUser=(user==null?result:user).optString("id",a.apiUser);
        login=result;
    }
    private Map<String,String> headers() throws Exception {
        detect();
        if(a.accessToken.isEmpty() && (!isNew() || a.sessionCookie.isEmpty())) login();
        Map<String,String> result=new HashMap<>();
        if(!a.accessToken.isEmpty()) result.put("Authorization",isNew()?a.accessToken:"Bearer "+a.accessToken);
        if(isNew()){
            if(!a.apiUser.isEmpty()) result.put("New-Api-User",a.apiUser);
            if(!a.sessionCookie.isEmpty())result.put("Cookie",a.sessionCookie.contains("=")?a.sessionCookie:"session="+a.sessionCookie);
        }
        return result;
    }
    JSONObject call(String path,boolean post,JSONObject payload) throws Exception {
        JSONObject b=http.send(base,path,post,payload,headers()).body;
        if(post && isNew() && Arrays.asList(CLAIMS).contains(path) && Boolean.FALSE.equals(b.opt("success"))
                && b.optString("message").toLowerCase(Locale.ROOT).matches(".*(已签到|已经签到|重复签到|already checked[ -]in).*"))
            return new JSONObject().put("already",true);
        accepted(b);
        if(path.startsWith("/claim/") || path.startsWith("/perks/")) return b;
        if(backend.equals("ninek") && b.optInt("code")!=200) throw new Issue("NineK 未确认响应");
        if(!isNew()&&!backend.equals("oneimg")&&!backend.equals("ninek") && b.optInt("code",-1)!=0)
            throw new Issue("站点未确认响应");
        return b;
    }
    JSONObject get(String path) throws Exception {
        try {return call(path,false,null);}
        catch(Issue e){
            if(e.status!=401 || attemptedLogin) throw e;
            login();
            return call(path,false,null);
        }
    }
    static Double number(JSONObject d,String...keys){
        if(d==null)return null;
        for(String key:keys) if((d.opt(key) instanceof Number || d.opt(key) instanceof String) && Double.isFinite(d.optDouble(key)))return d.optDouble(key);
        return null;
    }
    Double balance() throws Exception {
        JSONObject profile;
        switch(detect()){
            case "newapi":
                profile=data(get("/api/user/self"));
                if(profile.has("id")){
                    String uid=String.valueOf(profile.get("id"));
                    if(!a.apiUser.isEmpty() && !uid.equals(a.apiUser))throw new Issue("登录身份与用户 ID 不符");
                    a.apiUser=uid;
                }
                Double raw=number(profile,"free_quota","quota","remaining_quota");
                if(raw!=null)return raw/scale;
                return number(profile,"balance","credit");
            case "oneimg":
                if(!a.apiUser.matches("[A-Za-z0-9_-]+"))headers();
                if(!a.apiUser.matches("[A-Za-z0-9_-]+"))throw new Issue("读取 OneImg 余额需要用户 ID");
                return number(data(get(ONE+"/users/"+a.apiUser+"/profile")),"credits");
            case "ninek":
                Double amount=number(data(get("/api/relay/overview?section=profile")),"balance");
                return amount!=null?amount:number(data(get("/api/user/me")),"balance");
            default:
                if(base.equals(Rules.LUNA)){
                    profile=data(get(V1+"/user/profile"));
                    for(String key:new String[]{"user","profile","account",""}){
                        Double n=number(key.isEmpty()?profile:profile.optJSONObject(key),"free_balance","free_quota","balance");
                        if(n!=null)return n;
                    }
                }
                return number(data(get(V1+"/auth/me")),"free_balance","free_quota","balance");
        }
    }
    private Boolean checked(JSONObject result){
        if(result==null)return null;
        for(String key:new String[]{"daily_claimed","checked_in_today","claimed_today","checked_in","checkedIn","already_checked_in"})
            if(result.opt(key) instanceof Boolean)return result.optBoolean(key);
        return null;
    }
    private Boolean newStatus(String path)throws Exception {
        try{
            JSONObject row=data(get(path+"?month="+YearMonth.now(base.equals(Rules.ZX)?Rules.CHINA:ZoneId.systemDefault())));
            if(row.opt("today_checked_in") instanceof Boolean)return row.optBoolean("today_checked_in");
            return checked(row.optJSONObject("stats")!=null?row.getJSONObject("stats"):row);
        }catch(Exception ignored){return null;}
    }
    private boolean claimNew() throws Exception {
        if(Boolean.TRUE.equals(checked(login)))return true;
        if(a.mechanism.equals("login_bonus")){
            if(login==null)login();
            Boolean flag=checked(login);
            if(flag==null)throw new Issue("登录成功但站点未确认签到");
            return flag;
        }
        if(Boolean.TRUE.equals(newStatus(CLAIMS[1])))return false;
        if(settings!=null && Boolean.FALSE.equals(settings.opt("checkin_enabled")))throw new Issue("站点未开放签到");
        for(String route:CLAIMS){
            try{
                JSONObject r=call(route,true,new JSONObject());
                if(r.optBoolean("already"))return false;
                Boolean confirmed=checked(r.optJSONObject("data"));
                if(confirmed==null) confirmed=checked(r);
                if(Boolean.FALSE.equals(confirmed)||Boolean.FALSE.equals(r.opt("data"))
                        || !Boolean.TRUE.equals(r.opt("success")) && !Boolean.TRUE.equals(confirmed))
                    throw new Issue("站点未确认签到");
                return true;
            } catch(Exception e){
                if(e instanceof Issue && ((Issue)e).missing()) continue;
                if(Boolean.TRUE.equals(newStatus(route)))return false;
                throw e;
            }
        }
        if(a.mechanism.equals("auto") && a.loginMethod.equals("password")){
            if(login==null)login();
            if(checked(login)!=null)return checked(login);
        }
        throw new Issue("未找到签到接口，请到官网确认是否为登录奖励");
    }
    private JSONObject status(String route)throws Exception{
        JSONObject r=get(route);
        if(backend.equals("jarvis")){
            JSONObject c=r.getJSONObject("checkin");
            if(!Boolean.FALSE.equals(r.getJSONObject("user").opt("banned"))
                    || !c.getString("today").matches("[0-9]{8}"))throw new Issue("无法确认今日补给权限");
            return new JSONObject().put("checked_in",c.get("done"));
        }
        if(backend.equals("claim"))return r.put("can_checkin",r.getDouble("available")>=0.01);
        return data(r);
    }
    private boolean claimWithStatus() throws Exception {
        String route=path(backend,false);
        JSONObject status=status(route);
        Boolean done=checked(status);
        if(done==null)throw new Issue("站点未返回当日签到标记");
        if(done) return false;
        if(backend.equals("redeem") && !status.has("enabled") && status.optDouble("reward",0)<=0)
            throw new Issue("当日兑换奖励暂未开放");
        if(status.optBoolean("turnstile_required")) throw new Issue("需在官网完成人机验证");
        for(String key:new String[]{"enabled","can_checkin","daily_available","can_claim"})
            if(Boolean.FALSE.equals(status.opt(key))) throw new Issue("当前未开放签到");
        JSONObject payload=null;
        if(backend.equals("oneimg")||base.equals("https://free.hiyo.top"))payload=new JSONObject();
        if(backend.equals("sub2api"))payload=new JSONObject().put("turnstile_token","");
        Exception error=null;
        try {call(path(backend,true),true,payload);} catch(Exception ex){error=ex;}
        // A lost response can still mean the reward was granted. Only read back.
        if(Boolean.TRUE.equals(checked(status(route))))return true;
        if(error!=null) throw error;
        throw new Issue("尚未确认入账，请稍后核对");
    }
    boolean run(boolean check) {
        try {
            if(check && "visit".equals(a.mechanism)) throw new Issue("请打开官网完成访问签到");
            detect();
            Double before=null;
            try {before=balance();}
            catch(Exception e){if(!check || isNew() || attemptedLogin && login==null || e instanceof Issue && ((Issue)e).status==401)throw e;}
            if(!check){
                if(before==null)throw new Issue("未读取到余额");
                a.quota=before; a.balanceStatus="已更新";return true;
            }
            if(before!=null)a.quota=before;
            a.quotaBefore=before; a.quotaGain=null;
            boolean claimed=isNew()?claimNew():claimWithStatus();
            OffsetDateTime now=OffsetDateTime.now();
            a.lastSuccess=true; a.lastCheckedIn=claimed; a.lastRunAt=now.toString();
            a.successDay=now.toLocalDate().toString();a.failures=0;a.lastError="";
            a.lastStatus=claimed?"签到成功":"今日已签到";
            try{
                Double after=balance();
                if(after==null)throw new Issue("未读取到余额");
                a.quota=after;a.balanceStatus="已更新";
                if(before!=null)a.quotaGain=after-before;
            }catch(Exception e){a.balanceStatus=SiteHttp.error(e);}
            return true;
        }catch(Exception e){
            if(check){
                a.lastStatus=a.lastError=SiteHttp.error(e);
                a.lastSuccess=false;a.lastCheckedIn=null;a.failures++;
                a.lastRunAt=OffsetDateTime.now().toString();
            } else a.balanceStatus=SiteHttp.error(e);
            return false;
        }
    }
}
