package com.example.checkin;

import android.text.InputType;
import android.view.*;
import android.widget.*;
import java.time.OffsetDateTime;
import java.util.*;
import com.example.checkin.AccountStore.Account;
import static com.example.checkin.MobileFeatureClient.*;
import static com.example.checkin.PanelUi.value;

final class FeatureSheets {
    private final MainActivity host;
    private final PanelUi u;
    FeatureSheets(MainActivity host){this.host=host;u=host.u;}

    void history(int kind,List<Account> accounts){
        PanelUi.Sheet s=u.new Sheet(title(kind));
        List<Account> items=targets(accounts,kind);
        if(items.isEmpty())u.add(s.body,u.text(kind==ZX?"请先添加 api.12zx.net 的账号":"添加账号后可在这里检查更新。",14,u.muted),4);
        if(kind==ZX&&!items.isEmpty()){
            u.add(s.body,u.text("18 小时内到期的公益余额和令牌会显示提醒，续期操作在官网完成。",13,u.soft),0);
        }
        boolean unread=false;
        for(Account a:items){
            String raw=kind==NEWS?a.news:a.models;
            int count=kind==ZX?0:Monitor.count(raw);
            unread|=count>0;
            String label=kind==NEWS?a.baseUrl.substring(8):a.name;
            LinearLayout block=u.card(false);
            TextView heading=u.title(label+(count>0?"  ·  "+count+" 条未读":""),15);
            if(count>0)heading.setTextColor(u.blue);
            block.addView(heading);
            String detail=kind==ZX?(a.renewalAt.isEmpty()?"尚未检查":AccountCards.time(a.renewalAt)+"  "+a.renewalInfo):Monitor.text(raw);
            TextView t=u.text(detail,13,u.soft);t.setTextIsSelectable(true);
            t.setMaxLines(4);t.setEllipsize(android.text.TextUtils.TruncateAt.END);u.add(block,t,6);
            if(kind==ZX){
                CheckBox auto=u.check("后台检查续期状态",a.renewalEnabled);
                auto.setOnClickListener(v->host.change(a,n->n.renewalEnabled=auto.isChecked()));
                u.add(block,auto,4);
            }
            Button view=u.plain("查看详情",()->{
                u.message(label,detail);
                if(count>0){mark(a,kind);heading.setText(label);heading.setTextColor(u.ink);}
            });
            Button action=kind==ZX?u.normal("官网续期",()->host.open(a,"/tokens")):
                    u.normal("检查更新",()->{s.dismiss();host.runOne(a,kind);});
            u.add(block,u.buttons(view,action),8);u.add(s.body,block,8);
        }
        s.cancel("关闭");
        if(unread)s.foot(u.plain("全部已读",()->{
            for(Account a:items)if(Monitor.count(kind==NEWS?a.news:a.models)>0)mark(a,kind);
            s.dismiss();
        }));
        if(!items.isEmpty())s.foot(u.primary("检查全部",()->{s.dismiss();host.runList(items,kind);}));
        s.show();
    }
    private void mark(Account a,int kind){
        try{
            Account now=host.store.find(a.id);
            if(now==null||!a.baseUrl.equals(now.baseUrl))return;
            if(kind==NEWS&&now.news.equals(a.news))now.news=Monitor.markRead(now.news);
            else if(kind==MODELS&&now.models.equals(a.models))now.models=Monitor.markRead(now.models);
            else return;
            if(!host.store.save(now,kind==NEWS?a.news:null))host.toast("内容已更新，请再次查看");
        }catch(org.json.JSONException|IllegalStateException e){host.toast("未能更新已读状态");}
    }
    void site(Account a){
        if(!Rules.LUNA.equals(a.baseUrl))return;
        PanelUi.Sheet s=u.new Sheet("露娜 · "+a.name);
        u.add(s.body,u.text("按北京时间划分日期。每项每天最多提交一次，提交后若未确认结果，请到官网核对。",13,u.soft),0);
        if(!a.featureStatus.isEmpty())u.add(s.body,u.text(a.featureStatus,14,u.blue),10);
        u.add(s.body,u.buttons(u.normal("抽卡状态",()->{s.dismiss();host.runOne(a,CARDS);}),
                u.normal("抽一次",()->u.confirm("确认抽卡","将消耗站点免费额度，请先查看抽卡状态确认费用。","抽一次",false,
                        ()->{s.dismiss();host.runOne(a,DRAW);}))),12);
        CheckBox draw=u.check("每日自动抽一次，按站点规则扣费",a.luckyAutoDrawEnabled);
        u.add(s.body,draw,4);
        u.add(s.body,u.buttons(u.normal("聚宝盆状态",()->{s.dismiss();host.runOne(a,POT);}),
                u.normal("参与本轮",()->u.confirm("参与聚宝盆","参与本轮将投入 1000 免费额度。","确认参与",false,
                        ()->{s.dismiss();host.runOne(a,ENTER);}))),12);
        CheckBox pot=u.check("每天自动参与，投入 1000 免费额度",a.lunaPotEnabled);
        u.add(s.body,pot,4);
        u.add(s.body,u.buttons(u.normal("套牛状态",()->{s.dismiss();host.runOne(a,LASSO);}),
                u.normal("前往官网",()->host.open(a,""))),12);
        s.cancel("取消");s.foot(u.primary("保存设置",()->{
            host.change(a,current->{current.luckyAutoDrawEnabled=draw.isChecked();current.lunaPotEnabled=pot.isChecked();});s.dismiss();
        }));s.show();
    }
    void chat(Account a){
        if(!Rules.gateway(a))return;
        PanelUi.Sheet s=u.new Sheet((Rules.NINE.equals(a.baseUrl)?"NineK":"Chatflows")+" 自动请求");
        s.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        LinearLayout b=s.body;
        u.add(b,u.text("每 3 天在北京时间零点后发送一次，系统省电可能延迟。请求会消耗额度，主模型失败时最多尝试一个备用模型。读取列表不会生成回答。",13,u.soft),0);
        if(!a.enabled||!PanelJob.enabled(host))u.add(b,u.text("账号或后台已停用，定时请求暂停。",13,u.orange),6);
        CheckBox active=u.check("启用自动请求",a.chatRequestEnabled);u.add(b,active,8);
        EditText key=u.field(b,"模型 API Key",a.chatKey.isEmpty()?"请输入模型调用密钥":"已保存，留空保留","",true);
        CheckBox forget=u.check("清除已保存的密钥",false);
        if(!a.chatKey.isEmpty())u.add(b,forget,4);
        List<String> models=new ArrayList<>();
        if(!a.chatKey.isEmpty()&&!a.chatRequestModel.isEmpty())models.add(a.chatRequestModel);
        String[] chosen={a.chatRequestModel};
        Button select=u.normal(chosen[0].isEmpty()?"请选择模型":chosen[0],()->{
            if(models.isEmpty()){s.fail("请先读取可用模型");return;}
            u.choose("默认模型",models.toArray(new String[0]),models.indexOf(chosen[0]),i->{
                chosen[0]=models.get(i);
                ((Button)b.findViewWithTag("model")).setText(chosen[0]);
            });
        });
        select.setTag("model");
        Button load=u.plain("读取可用模型",()->{});
        u.add(b,load,6);u.add(b,select,4);
        Runnable reset=()->{models.clear();chosen[0]="";select.setText("请选择模型");};
        forget.setOnCheckedChangeListener((v,on)->{
            if(on){active.setChecked(false);key.setText("");}
            reset.run();
        });
        u.watch(key,()->{if(key.length()>0)forget.setChecked(false);reset.run();});
        EditText prompt=u.field(b,"请求内容","输入请求内容",a.chatRequestPrompt,false);
        prompt.setSingleLine(false);prompt.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        prompt.setMinLines(3);prompt.setMaxLines(8);prompt.setGravity(Gravity.TOP|Gravity.START);
        if(!a.chatStatus.isEmpty())u.add(b,u.text(a.chatStatus,13,u.soft),8);
        if(a.chatRequestEnabled)u.add(b,u.text("下次计划（手机时间） "+AccountCards.time(a.chatRequestNextAt),13,u.muted),6);
        if(a.enabled&&a.chatRequestEnabled){
            u.add(b,u.plain("立即请求",()->u.confirm("立即请求","使用已保存的配置，可能消耗额度。","确认发送",false,()->{
                s.dismiss();host.runOne(a,CHAT);
            })),4);
        }
        s.cancel("关闭");
        Button save=u.primary("保存设置",()->{
            String nextKey=forget.isChecked()?"":key.length()>0?value(key):a.chatKey;
            if(!nextKey.isEmpty()&&(!nextKey.matches("[!-~]{1,1024}")||nextKey.equals(a.accessToken))){
                s.fail("请填写有效的模型调用密钥");return;
            }
            if(active.isChecked()&&(nextKey.isEmpty()||!models.contains(chosen[0]))){
                s.fail("请用当前密钥读取列表并选择模型");return;
            }
            if(value(prompt).isEmpty()||prompt.length()>20000){s.fail("请求内容需为 1 至 20000 个字符");return;}
            Account now=host.store.find(a.id);
            if(now==null||now.revision!=a.revision){s.fail("账号已更新，请重新打开设置");return;}
            if(!nextKey.equals(a.chatKey)){
                now.chatStatus="";now.chatFailures=0;
                if(now.modelKey.isEmpty())now.models="{}";
            }
            now.chatKey=nextKey;now.chatRequestEnabled=active.isChecked();
            now.chatRequestModel=chosen[0];now.chatRequestPrompt=value(prompt);
            if(active.isChecked()&&(!a.chatRequestEnabled||now.chatRequestNextAt.isEmpty())){
                OffsetDateTime time=OffsetDateTime.now(Rules.CHINA);
                now.chatRequestNextAt=Rules.NINE.equals(a.baseUrl)?Rules.nextChat(time):time.toString();
            }
            if(!host.store.save(now)){s.fail("账号已修改，请重试");return;}
            host.reload();host.toast("请求设置已保存");s.dismiss();
        });
        s.foot(save);
        if(Rules.CHAT.equals(a.baseUrl))u.add(b,u.text("首次开启后，Chatflows 会在下次后台检查时补发一次。",12,u.orange),6);
        load.setOnClickListener(v->{
            String use=forget.isChecked()?"":key.length()>0?value(key):a.chatKey;
            if(use.isEmpty()){s.fail("请填写模型 API Key");return;}
            s.error.setVisibility(View.GONE);
            for(View field:new View[]{key,forget,select,load,save})u.enable(field,false);
            load.setText("读取中…");
            EXECUTOR.execute(()->{
                List<String> result=new ArrayList<>();
                String error="";
                try{result.addAll(new RelayRequests(a,new SiteHttp.Direct()).models(use));}
                catch(Exception e){error=SiteHttp.error(e);}
                String issue=error;
                host.runOnUiThread(()->{
                    if(!host.alive()||!s.isShowing())return;
                    for(View field:new View[]{key,forget,select,load,save})u.enable(field,true);
                    load.setText("读取可用模型");
                    reset.run();
                    if(!issue.isEmpty()){s.fail(issue);return;}
                    models.addAll(result);select.performClick();
                });
            });
        });
        s.show();
    }
}
