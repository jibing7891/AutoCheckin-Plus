package com.example.checkin;

import android.graphics.*;
import android.graphics.drawable.GradientDrawable;
import android.view.*;
import android.widget.*;
import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.*;
import com.example.checkin.AccountStore.Account;
import static com.example.checkin.MobileFeatureClient.*;

final class AccountCards {
    private final MainActivity host;
    private final PanelUi u;
    private static final String[] PALETTE={"slate","blue","violet","emerald","amber","rose","cyan","fuchsia"};
    private static final int[] COLORS={0xff64748b,0xff3b82f6,0xff8b5cf6,0xff10b981,0xfff59e0b,0xfff43f5e,0xff06b6d4,0xffd946ef};
    private final Map<Long,Integer> colors=new HashMap<>();

    AccountCards(MainActivity activity){host=activity;u=host.u;}
    private String initials(Account a){
        return a.name.substring(0,a.name.offsetByCodePoints(0,Math.min(2,a.name.codePointCount(0,a.name.length())))).toUpperCase(Locale.ROOT);
    }
    void colors(List<Account> all){
        colors.clear();
        Map<String,Set<Integer>> groups=new HashMap<>();
        List<Account> sorted=new ArrayList<>(all);
        sorted.sort(Comparator.comparingLong(a->a.id));
        for(Account a:sorted){
            Set<Integer> used=groups.computeIfAbsent(initials(a),k->new HashSet<>());
            int index=a.name.hashCode()&7;
            for(int i=0;i<8&&used.contains(index);i++)index=(index+1)%8;
            used.add(index);
            int actual=Arrays.asList(PALETTE).indexOf(a.avatarColor);
            colors.put(a.id,actual<0?index:actual);
        }
    }
    private TextView face(Account a,int index,boolean dot){
        TextView v=u.title(dot?"":initials(a),13);v.setTextColor(Color.WHITE);v.setGravity(Gravity.CENTER);
        int color=COLORS[index];
        GradientDrawable g=u.round(color,30,0);
        if(dot){
            g.setColors(new int[]{Color.WHITE,color,Color.rgb(Color.red(color)/2,Color.green(color)/2,Color.blue(color)/2)});
            g.setGradientType(GradientDrawable.RADIAL_GRADIENT);
            g.setGradientCenter(.30f,.24f);g.setGradientRadius(u.dp(35));
        }
        v.setBackground(g);return v;
    }
    private void avatar(Account a){
        PanelUi.Sheet s=u.new Sheet("设置头像");
        for(int row=0;row<2;row++){
            boolean dot=row==1;
            u.add(s.body,u.text(dot?"小球":"字母",13,u.muted),dot?12:0);
            for(int line=0;line<2;line++){
                LinearLayout group=u.row();
                for(int i=0;i<4;i++){
                    int index=i+line*4;
                    LinearLayout box=u.row();box.setGravity(Gravity.CENTER);u.pad(box,2,6);
                    if(colors.get(a.id)==index&&dot=="dot".equals(a.avatarShape))box.setBackground(u.round(u.blueBg,12,u.blue));
                    box.addView(face(a,index,dot),u.square(36));box.setContentDescription((dot?"小球":"字母")+PALETTE[index]);
                    box.setOnClickListener(v->{
                        host.change(a,now->{now.avatarColor=PALETTE[index];now.avatarShape=dot?"dot":"letter";});s.dismiss();
                    });
                    group.addView(box,u.flex());
                }
                u.add(s.body,group,6);
            }
        }
        s.cancel("取消");s.show();
    }
    static String money(Account a,Double n){
        if(n==null)return "—";
        return String.format(Locale.ROOT,Rules.NINE.equals(a.baseUrl)?"$%.6f":"$%.2f",n);
    }
    static String time(String iso){
        try{
            ZonedDateTime t=OffsetDateTime.parse(iso).atZoneSameInstant(ZoneId.systemDefault());
            return t.format(DateTimeFormatter.ofPattern(t.toLocalDate().equals(LocalDate.now())?"HH:mm":"MM-dd HH:mm"));
        }catch(Exception unset){return "—";}
    }
    private TextView chip(Account a){
        String title=a.enabled?"未运行":"已停用";int bg=u.field,fg=u.soft;
        if("visit".equals(a.mechanism)){title="官网手动";bg=u.blueBg;fg=u.blue;}
        else if(a.lastSuccess!=null){
            if(!a.lastSuccess){title="失败";bg=u.redBg;fg=u.red;}
            else if(!LocalDate.now().toString().equals(a.successDay)){title="待签到";bg=u.orangeBg;fg=u.orange;}
            else if(Boolean.TRUE.equals(a.lastCheckedIn)){title="签到成功";bg=u.greenBg;fg=u.green;}
            else if(Boolean.FALSE.equals(a.lastCheckedIn)){title="今日已签";bg=u.blueBg;fg=u.blue;}
            else{title="未确认";bg=u.orangeBg;fg=u.orange;}
        }
        TextView v=u.text(title,12,fg);v.setBackground(u.round(bg,18,0));u.pad(v,10,5);
        return v;
    }
    View build(Account a,int index,int total,boolean selected,boolean open,boolean busy){
        LinearLayout container=u.column();
        LinearLayout box=u.card(selected), header=u.row();
        container.addView(box,u.fill());u.gap(container,12);
        TextView face=face(a,colors.getOrDefault(a.id,0),"dot".equals(a.avatarShape));
        face.setOnClickListener(v->avatar(a));face.setContentDescription("设置头像 "+a.name);
        header.addView(face,u.square(36));u.gap(header,10);
        LinearLayout detail=u.column();TextView name=u.title(a.name,16);
        TextView site=u.text(a.baseUrl.replaceFirst("^https://",""),12,u.blue);
        if(!open){u.oneLine(name);u.oneLine(site);}
        detail.addView(name);u.add(detail,site,2);
        detail.setOnClickListener(v->host.open(a,""));
        header.addView(detail,u.flex());
        CheckBox mark=u.check("",selected);mark.setContentDescription("选择 "+a.name);
        mark.setOnClickListener(v->host.toggle(a.id,false));u.enable(mark,!busy);
        header.addView(mark,u.square(40));box.addView(header,u.fill());

        LinearLayout line=u.row();line.addView(chip(a));u.gap(line,6);
        TextView label=u.text("余额",12,u.muted);label.setGravity(Gravity.END);line.addView(label,u.flex());u.gap(line,6);
        TextView amount=u.title(money(a,a.quota),16);amount.setTypeface(Typeface.MONOSPACE,Typeface.BOLD);
        amount.setMaxWidth(u.dp(u.compact?126:180));line.addView(amount);
        u.add(box,line,10);
        LinearLayout info=u.row();
        boolean manual=a.mechanism.equals("visit");
        String login=manual?"官网":AccountForms.label(a.loginMethod,AccountForms.METHODS,AccountForms.LABELS);
        TextView method=u.text(login,12,u.muted);
        u.withIcon(method,manual?R.drawable.ic_system:a.loginMethod.equals("password")?R.drawable.ic_key:
                a.loginMethod.equals("session")?R.drawable.ic_session:R.drawable.ic_token,u.muted);
        info.addView(method);
        TextView last=u.text("最近运行 "+time(a.lastRunAt),12,u.muted);last.setGravity(Gravity.END);info.addView(last,u.flex());
        u.add(box,info,8);
        if(!a.enabled&&a.lastSuccess!=null)u.add(box,u.text("自动签到已停用",12,u.orange),6);
        if(Boolean.FALSE.equals(a.lastSuccess)||a.quotaGain!=null&&a.quotaGain>0){
            boolean error=Boolean.FALSE.equals(a.lastSuccess);
            TextView note=u.text(error?a.lastError:"本次余额增加 "+money(a,a.quotaGain),13,error?u.red:u.green);
            if(!open){note.setMaxLines(2);note.setEllipsize(android.text.TextUtils.TruncateAt.END);}
            u.add(box,note,7);
        }
        Button check=u.action(manual?"打开官网":"签到",u.blueBg,u.blue,()->host.runOne(a,CHECK));
        Button refresh=u.normal("刷新余额",()->host.runOne(a,BALANCE));
        u.enable(check,!busy);u.enable(refresh,!busy&&(!manual||!a.password.isEmpty()||!a.accessToken.isEmpty()||!a.sessionCookie.isEmpty()));
        Button more=u.action(open?"收起":"更多",0,u.soft,()->host.toggle(a.id,true));
        if(!open)more.setCompoundDrawables(null,null,u.icon(R.drawable.ic_down,u.soft,16),null);
        u.add(box,u.buttons(check,refresh,more),12);
        if(!open)return container;
        u.gap(box,12);View rule=new View(host);rule.setBackgroundColor(u.edge);box.addView(rule,-1,u.dp(1));
        String mode=AccountForms.label(a.mechanism,AccountForms.STRATEGIES,AccountForms.MODES);
        u.add(box,u.text("签到方式 · "+mode+(a.checkinAfter.isEmpty()?"":" · "+a.checkinAfter+" 起"),13,u.soft),12);
        if(!a.balanceStatus.isEmpty()&&!a.balanceStatus.equals("已更新"))u.add(box,u.text("余额 · "+a.balanceStatus,12,u.orange),6);
        if(!a.chatStatus.isEmpty())u.add(box,u.text("自动请求 · "+a.chatStatus,12,u.soft),6);
        if(!a.featureStatus.isEmpty())u.add(box,u.text(a.featureStatus,12,u.soft),6);
        if(!manual){
            CheckBox enabled=u.check("启用自动签到",a.enabled);
            enabled.setOnClickListener(v->host.change(a,current->current.enabled=enabled.isChecked()));
            u.add(box,enabled,4);
        }
        if(Rules.gateway(a))u.add(box,u.action(a.chatRequestEnabled?"自动请求 · 已开启":"自动请求设置",u.blueBg,u.blue,()->host.chat(a)),8);
        if(Rules.LUNA.equals(a.baseUrl))u.add(box,u.action("露娜抽卡、聚宝盆与套牛",u.blueBg,u.blue,()->host.more(a)),8);
        u.add(box,u.buttons(u.normal("编辑账号",()->host.forms.edit(a)),u.normal("打开官网",()->host.open(a,""))),8);
        if(total>1){
            Button up=u.normal("上移",()->host.swap(a.id,index-1)),down=u.normal("下移",()->host.swap(a.id,index+1));
            u.enable(up,index>0);u.enable(down,index<total-1);u.add(box,u.buttons(up,down),8);
        }
        u.add(box,u.buttons(u.normal("站点类型",()->host.runOne(a,TYPE)),
                u.action("删除账号",u.redBg,u.red,()->host.delete(new HashSet<>(Collections.singleton(a.id))))),8);
        return container;
    }
}
