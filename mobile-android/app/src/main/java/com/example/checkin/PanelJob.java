package com.example.checkin;

import android.app.*;
import android.app.job.*;
import android.content.*;
import android.os.Handler;
import java.time.*;
import java.util.*;
import com.example.checkin.AccountStore.Account;
import static com.example.checkin.MobileFeatureClient.*;

/** Periodic work runs under Android's network and battery constraints. */
public final class PanelJob extends JobService {
    private static final int ID=117;
    private static final String CHANNEL="checkin-results";
    private volatile JobParameters running;

    static boolean enabled(Context context){
        return context.getSharedPreferences("jobs",0).getBoolean("active",true);
    }
    static boolean monitors(Context context){
        return context.getSharedPreferences("jobs",0).getBoolean("monitor",true);
    }
    static void configure(Context context,boolean enabled,boolean monitor){
        context.getSharedPreferences("jobs",0).edit().putBoolean("active",enabled).putBoolean("monitor",monitor).apply();
        schedule(context);
    }
    static void schedule(Context context){
        JobScheduler scheduler=context.getSystemService(JobScheduler.class);
        if(!enabled(context)){scheduler.cancel(ID);return;}
        if(scheduler.getPendingJob(ID)==null){
            scheduler.schedule(new JobInfo.Builder(ID,new ComponentName(context,PanelJob.class))
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setPersisted(true).setPeriodic(15*60_000L).build());
        }
    }
    @Override public boolean onStartJob(JobParameters job){
        running=job;
        EXECUTOR.execute(()->{
            boolean retry=false;
            try{process(job);}catch(RuntimeException e){retry=true;}
            boolean reschedule=retry;
            new Handler(getMainLooper()).post(()->{
                if(running==job){running=null;jobFinished(job,reschedule);}
            });
        });
        return true;
    }
    @Override public boolean onStopJob(JobParameters job){
        if(running==job)running=null;
        return enabled(this);
    }
    private void process(JobParameters job){
        AccountStore store=new AccountStore(this);
        Result actions=new Result(),updates=new Result();
        Set<String> news=new HashSet<>();
        List<Account> accounts=store.list();
        // Prioritize today's actions over slower catalog reads on constrained devices.
        for(int kind:new int[]{CHECK,CHAT,DRAW,ENTER,ZX,NEWS,MODELS}){
            for(Account a:accounts){
                if(running!=job||!enabled(this))return;
                if(!a.enabled||"visit".equals(a.mechanism))continue;
                OffsetDateTime now=OffsetDateTime.now();
                switch(kind){
                    case CHECK:if(!Rules.due(a,now))continue;break;
                    case CHAT:if(!RelayRequests.due(a,now))continue;break;
                    case DRAW:case ENTER:
                        if(!LunaFeatures.due(a,kind,now))continue;
                        break;
                    case ZX:
                        if(!monitors(this)||!Rules.ZX.equals(a.baseUrl)||!a.renewalEnabled||!Rules.elapsed(a.renewalAt,360))continue;
                        break;
                    case NEWS:if(!monitors(this)||!news.add(a.baseUrl))continue;break;
                    case MODELS:if(!monitors(this))continue;break;
                }
                perform(store,a,kind,kind<=ZX?updates:actions);
            }
        }
        if(actions.success+actions.failed+updates.alerts>0){
            String text=actions.success+actions.failed>0?actions.summary():"";
            if(updates.alerts>0)text+="  "+updates.alerts+" 项站点更新";
            notifyResults(text.trim());
        }
    }
    private void notifyResults(String message){
        NotificationManager nm=getSystemService(NotificationManager.class);
        if(!nm.areNotificationsEnabled())return;
        nm.createNotificationChannel(new NotificationChannel(CHANNEL,"签到结果",NotificationManager.IMPORTANCE_DEFAULT));
        PendingIntent open=PendingIntent.getActivity(this,ID,new Intent(this,MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT);
        try{
            nm.notify(ID,new Notification.Builder(this,CHANNEL).setContentTitle("自动签到 · 后台任务")
                    .setContentText(message).setContentIntent(open).setSmallIcon(R.drawable.ic_calendar)
                    .setAutoCancel(true).build());
        }catch(SecurityException ignored){/* Notifications can be disabled while the job runs. */}
    }
}
