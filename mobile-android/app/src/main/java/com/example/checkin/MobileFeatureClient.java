package com.example.checkin;

import android.os.Handler;
import android.os.Looper;
import org.json.JSONObject;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.*;
import com.example.checkin.AccountStore.Account;
import com.example.checkin.SiteHttp.Issue;

/** Shared foreground and JobScheduler worker. One in-flight action per account. */
final class MobileFeatureClient {
    static final int NEWS=0,MODELS=1,ZX=2,CHECK=3,BALANCE=4,TYPE=5,CHAT=6,
            CARDS=7,DRAW=8,POT=9,ENTER=10,LASSO=11;
    static final ExecutorService EXECUTOR=Executors.newFixedThreadPool(3);
    private static final Set<Long> ACTIVE=ConcurrentHashMap.newKeySet();
    static String title(int kind){
        return new String[]{"站点公告","模型监测","12ZX 续期","签到","刷新余额","站点类型","自动请求",
                "抽卡状态","露娜抽卡","聚宝盆","参与聚宝盆","套牛状态"}[kind];
    }
    static final class Result {
        int success,failed,alerts;
        final StringBuilder details=new StringBuilder();
        String summary(){return "成功 "+success+" 个，失败 "+failed+" 个";}
        void add(Account a,boolean ok,String message){
            if(ok)success++;else failed++;
            details.append(a.name).append("  ·  ").append(ok?"":"失败\n").append(message).append("\n\n");
        }
    }
    static List<Account> targets(List<Account> accounts,int kind){
        ArrayList<Account> result=new ArrayList<>();
        Set<String> seen=new HashSet<>();
        for(Account a:accounts){
            if(kind==NEWS&&!seen.add(a.baseUrl))continue;
            if(kind==ZX&&!Rules.ZX.equals(a.baseUrl))continue;
            if(kind==CHECK&&"visit".equals(a.mechanism))continue;
            result.add(a);
        }
        return result;
    }
    static void run(AccountStore store,List<Account> accounts,int kind,BiConsumer<Integer,Integer> progress,Consumer<Result> done){
        Handler main=new Handler(Looper.getMainLooper());
        EXECUTOR.execute(()->{
            Result result=new Result();
            for(Account item:accounts){
                Account copy=store.find(item.id);
                if(copy==null||copy.revision!=item.revision)result.add(item,false,"账号已更新或删除，已跳过");
                else perform(store,copy,kind,result);
                int count=result.success+result.failed;
                main.post(()->progress.accept(count,accounts.size()));
            }
            main.post(()->done.accept(result));
        });
    }
    private static void save(AccountStore store,Account a)throws Issue{
        if(!store.save(a))throw new Issue("账号已修改，本次结果未覆盖新设置");
    }
    static void perform(AccountStore store,Account a,int kind,Result result){
        if(!ACTIVE.add(a.id)){result.add(a,false,"此账号正在执行，请稍后重试");return;}
        try{
            Account current=store.find(a.id);
            if(current==null||current.revision!=a.revision)throw new Issue("账号已更新或删除，已跳过");
            if(kind==NEWS)a.news=current.news;
            CheckinClient c=new CheckinClient(a,new SiteHttp.Direct());
            String message;
            boolean ok=true;
            switch(kind){
                case CHECK:case BALANCE:
                    ok=c.run(kind==CHECK);
                    message=kind==CHECK?a.lastStatus:(ok?"余额 "+AccountCards.money(a,a.quota):a.balanceStatus);
                    if(kind==CHECK&&ok&&a.quota!=null)message+=" · 余额 "+AccountCards.money(a,a.quota);
                    break;
                case TYPE:
                    String key=c.detect();
                    message=AccountForms.label(key,AccountForms.BACKENDS,AccountForms.KINDS)+
                            (a.backend.equals("auto")?" · 依据站点配置和公开信息":" · 手动设置");
                    result.add(a,true,message);return;
                case NEWS:case MODELS:
                    boolean models=kind==MODELS;
                    String old=models?a.models:a.news;
                    String state;
                    try{
                        Monitor monitor=new Monitor(c);
                        state=models?monitor.catalog():monitor.announcements();
                        message=Monitor.text(state);
                        result.alerts+=Math.max(0,Monitor.count(state)-Monitor.count(old));
                    }catch(Exception e){
                        ok=false;message=SiteHttp.error(e);
                        state=Monitor.state(old).put("error",message).toString();
                    }
                    if(models)a.models=state;else a.news=state;
                    a.monitorAt=OffsetDateTime.now().toString();
                    break;
                case ZX:
                    try{
                        message=new Monitor(c).renewal();
                        if(message.startsWith("需关注")&&!message.equals(a.renewalInfo))result.alerts++;
                        a.renewalInfo=message;
                    }catch(Exception e){
                        ok=false;message=SiteHttp.error(e);
                        a.renewalInfo="读取失败 · "+message;
                    }
                    a.renewalAt=OffsetDateTime.now().toString();break;
                case CHAT:
                    if(!a.enabled||!a.chatRequestEnabled||!Rules.gateway(a))throw new Issue("自动请求未启用");
                    OffsetDateTime now=OffsetDateTime.now(Rules.CHINA);
                    // Reserve the slot before sending. A terminated process must not immediately bill again.
                    a.chatRequestNextAt=Rules.nextChat(now);
                    a.chatStatus="等待站点回执 · "+AccountCards.time(now.toString());
                    save(store,a);
                    try{
                        message=new RelayRequests(a,c.http).execute();
                        a.chatFailures=0;
                    }catch(Exception e){
                        ok=false;message=SiteHttp.error(e);
                        a.chatRequestNextAt=now.plusMinutes(15L<<Math.min(4,a.chatFailures++)).toString();
                    }
                    a.chatStatus=(ok?"":"失败 · ")+message+" · "+AccountCards.time(now.toString());
                    break;
                default:
                    try{message=new LunaFeatures(c,()->save(store,a)).action(kind);}
                    catch(Exception e){ok=false;message=SiteHttp.error(e);}
                    a.featureStatus=title(kind)+" · "+message;
            }
            if(kind==NEWS){
                if(!store.save(a,current.news))throw new Issue("公告已更新，请重新检查");
            }else save(store,a);
            result.add(a,ok,message);
        }catch(Exception e){result.add(a,false,SiteHttp.error(e));}
        finally{ACTIVE.remove(a.id);}
    }
}
