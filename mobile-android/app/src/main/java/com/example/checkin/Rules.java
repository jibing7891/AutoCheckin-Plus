package com.example.checkin;

import java.net.URI;
import java.time.*;
import java.util.*;
import com.example.checkin.AccountStore.Account;

final class Rules {
    static final ZoneId CHINA=ZoneId.of("Asia/Shanghai");
    static final String LUNA="https://freeapi.site", NINE="https://ninek.eu.cc", CHAT="https://ai.chatflowsai.com",
            ONE="https://oneimg.cc", ZX="https://api.12zx.net";
    static String origin(String input){
        try{
            URI uri=new URI(input.trim());
            if(!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost()==null || uri.getUserInfo()!=null ||
                    uri.getRawQuery()!=null || uri.getFragment()!=null || uri.getPort()==0 || uri.getPort()>65535)
                throw new IllegalArgumentException();
            String url="https://"+uri.getHost().toLowerCase(Locale.ROOT)
                    + (uri.getPort()<0||uri.getPort()==443?"":":"+uri.getPort());
            String path=uri.getRawPath();
            if(!path.isEmpty()&&!path.equals("/") && !(url.equals(NINE)&&path.matches("/(relay|api/v1)/?")))
                throw new IllegalArgumentException();
            return url;
        }catch(Exception invalid){throw new IllegalArgumentException("请填写 HTTPS 站点根地址，例如 https://example.org");}
    }
    static boolean gateway(Account a){return a.baseUrl.equals(NINE)||a.baseUrl.equals(CHAT);}
    static String inputOrigin(String input){
        String url=input.trim().replaceFirst("^\\uFEFF","").trim();
        if(!url.contains("://")) url="https://"+url.replaceFirst("^/+","");
        return origin(url);
    }
    static void resetIdentity(Account a){
        a.lastSuccess=null; a.lastCheckedIn=null; a.quota=a.quotaBefore=a.quotaGain=null;
        a.failures=0; a.lastStatus="未运行"; a.lastError=a.lastRunAt=a.successDay=a.balanceStatus="";
        a.news=a.models="{}"; a.lastCheckinUnavailable=a.monitorAt=a.renewalAt=a.renewalInfo="";
        a.chatKey=a.modelKey=a.chatRequestModel=a.chatRequestNextAt=a.chatStatus="";
        a.chatRequestPrompt=defaultPrompt(a); a.chatFailures=0;
        a.chatRequestEnabled=a.luckyForumEnabled=a.luckyAutoDrawEnabled=a.lunaPotEnabled=a.lunaLassoEnabled=false;
        a.luckyForumTitle=a.luckyForumContent=a.featureStatus=a.potRound=a.drawDay=a.lassoDay=a.forumDay="";
    }
    static String defaultPrompt(Account a){
        return NINE.equals(a.baseUrl)?"请只回复 OK。":"你能帮我写一篇计算机导论论文吗";
    }
    static List<Account> targets(List<Account> all,List<Account> visible,Set<Long> selected){
        List<Account> out=new ArrayList<>();
        for(Account a:selected.isEmpty()?visible:all)
            if(!"visit".equals(a.mechanism)&&(selected.isEmpty()?a.enabled:selected.contains(a.id)))out.add(a);
        return out;
    }
    static String time(String raw){
        if(raw.isEmpty())return "";
        if(!raw.matches("([01][0-9]|2[0-3]):[0-5][0-9]"))throw new IllegalArgumentException("时间请用 24 小时制，如 09:10");
        return raw;
    }
    static boolean due(Account a,OffsetDateTime now) {
        if(!a.enabled||a.mechanism.equals("visit") || a.password.isEmpty()&&a.accessToken.isEmpty()&&a.sessionCookie.isEmpty())return false;
        if(a.successDay.equals(now.toLocalDate().toString()))return false;
        try{
            if(!a.checkinAfter.isEmpty() && now.toLocalTime().isBefore(LocalTime.parse(time(a.checkinAfter))))return false;
        }catch(IllegalArgumentException invalid){return false;}
        try{
            OffsetDateTime last=OffsetDateTime.parse(a.lastRunAt).withOffsetSameInstant(now.getOffset());
            if(Boolean.TRUE.equals(a.lastSuccess))return last.toLocalDate().isBefore(now.toLocalDate());
            return !last.plusMinutes(15L<<Math.max(0,Math.min(3,a.failures-1))).isAfter(now);
        }catch(java.time.format.DateTimeParseException absent){return true;}
    }
    static boolean elapsed(String last,long minutes) {
        try{return !OffsetDateTime.parse(last).plusMinutes(minutes).isAfter(OffsetDateTime.now());}
        catch(Exception unset){return true;}
    }
    static String nextChat(OffsetDateTime now){
        OffsetDateTime first=OffsetDateTime.parse("2026-12-08T00:00:00+08:00");
        return first.plusDays(now.isBefore(first)?0:(Duration.between(first,now).toDays()/3+1)*3).toString();
    }
    static void validate(Account a) {
        a.baseUrl=origin(a.baseUrl);time(a.checkinAfter);
        if(!Arrays.asList("password","session","access_token").contains(a.loginMethod))
            throw new IllegalArgumentException("请选择登录方式");
        if(a.name.trim().isEmpty())throw new IllegalArgumentException("需要账号名称");
        if("visit".equals(a.mechanism))return;
        if(a.loginMethod.equals("password") && (a.username.trim().isEmpty()||a.password.trim().isEmpty()))
            throw new IllegalArgumentException("请填写用户名和密码");
        if(a.loginMethod.equals("access_token")&&a.accessToken.isEmpty())throw new IllegalArgumentException("请填写访问令牌");
        if(a.loginMethod.equals("session")&&a.sessionCookie.isEmpty())throw new IllegalArgumentException("请填写本站登录 Cookie");
        for(String v:new String[]{a.accessToken,a.apiUser,a.sessionCookie,a.modelKey,a.chatKey})
            if(!v.matches("[ -~]*"))throw new IllegalArgumentException("凭据包含换行或无效字符");
    }
    static List<Account> batch(String base,String backend,String method,String raw,String shared,
                                String prefix,boolean suffix,String after,Set<String> existing){
        List<Account> result=new ArrayList<>();
        Set<String> names=new HashSet<>(existing);
        int line=0;
        shared=shared.trim().isEmpty()?"":shared;
        prefix=prefix.trim();
        String url=inputOrigin(base);
        for(String row:raw.replaceFirst("^\\uFEFF","").split("\\r\\n?|\\n")){
            line++;
            if(row.trim().isEmpty())continue;
            String[] f=row.split("\\t",-1);
            String error="第 "+line+" 行";
            Account a=new Account();a.baseUrl=url;a.backend=backend;a.loginMethod=method;a.checkinAfter=after;
            String name=f[0].trim();
            if(name.isEmpty())throw new IllegalArgumentException(error+"缺少名称");
            if(method.equals("password")){
                if(f.length>3 || f.length==1&&shared.isEmpty())throw new IllegalArgumentException(error+"需要用户名和密码");
                boolean shortRow=f.length==1||f.length==2&&shared.isEmpty();
                a.username=shortRow?name:f[1].trim();
                a.password=f.length==3&&!f[2].trim().isEmpty()?f[2]:f.length==2&&shortRow?f[1]:shared;
                if(f.length==1&&suffix)name="";
            }else{
                if(f.length!=2&&!(method.equals("access_token")&&f.length==3))
                    throw new IllegalArgumentException(error+(method.equals("access_token")?"需要两列或三列":"需要两列"));
                if(method.equals("session"))a.sessionCookie=f[1].trim();else a.accessToken=f[1].trim();
                if(f.length==3)a.sessionCookie=f[2].trim();
            }
            if(!name.startsWith(prefix))name=prefix+name;
            if(suffix&&!a.username.isEmpty())name+=a.username.substring(0,a.username.offsetByCodePoints(0,
                    Math.min(3,a.username.codePointCount(0,a.username.length()))));
            a.name=name;
            try{validate(a);}catch(IllegalArgumentException e){throw new IllegalArgumentException(error+"，"+e.getMessage());}
            if(!names.add(name))throw new IllegalArgumentException(error+"名称重复");
            result.add(a);
        }
        if(result.isEmpty())throw new IllegalArgumentException("请输入至少一个账号");
        return result;
    }
}
