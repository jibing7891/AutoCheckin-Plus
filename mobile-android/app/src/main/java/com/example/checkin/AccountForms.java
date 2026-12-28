package com.example.checkin;

import android.text.InputType;
import android.view.*;
import android.widget.*;
import java.util.*;
import com.example.checkin.AccountStore.Account;
import static com.example.checkin.PanelUi.value;
import static android.view.View.*;

final class AccountForms {
    static final String[] METHODS={"password","access_token","session"};
    static final String[] LABELS={"账号密码","访问令牌","本站会话"};
    static final String[] BACKENDS={"auto","newapi","sub2api","calendar","dashboard","redeem","claim","jarvis","oneimg","ninek"};
    static final String[] KINDS={"自动检测（推荐）","New API","Sub2API","日历签到","控制台签到","兑换签到","每日领取","Jarvis 补给","OneImg","NineK"};
    static final String[] STRATEGIES={"auto","login_bonus","visit"};
    static final String[] MODES={"自动检测","登录奖励","打开官网手动签到"};
    final MainActivity activity;
    final AccountStore store;
    final PanelUi u;
    AccountForms(MainActivity activity){
        this.activity=activity;u=activity.u;store=activity.store;
    }
    static String label(String key,String[] keys,String[] labels){
        int index=Arrays.asList(keys).indexOf(key);
        return index<0?key:labels[index];
    }
    private final class Picker {
        String key;
        Runnable changed=()->{};
        Picker(LinearLayout parent,String name,String initial,String[] keys,String[] labels){
            key=initial;
            u.add(parent,u.text(name,13,u.soft),14);
            Button b=u.action(label(key,keys,labels),u.field,u.ink,()->{});
            b.setGravity(Gravity.START|Gravity.CENTER_VERTICAL);
            b.setCompoundDrawables(null,null,u.icon(R.drawable.ic_down,u.soft,18),null);
            u.pad(b,12,12);
            b.setOnClickListener(v->u.choose(name,labels,Arrays.asList(keys).indexOf(key),i->{
                key=keys[i];b.setText(labels[i]);changed.run();
            }));
            u.add(parent,b,5);
        }
    }
    private Set<String> names(long ignore){
        HashSet<String> names=new HashSet<>();
        for(Account a:store.list())if(a.id!=ignore)names.add(a.name);
        return names;
    }
    private EditText address(LinearLayout body,String base){
        EditText url=u.field(body,"网站地址","https://example.org",base,false);
        url.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI);
        url.setSelection(url.length());
        return url;
    }
    private void saved(PanelUi.Sheet dialog,String text){
        dialog.dismiss();activity.reload();activity.toast(text);
    }
    private void protect(PanelUi.Sheet s){
        s.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
    }
    void edit(Account existing){
        boolean create=existing==null;
        Account old=create?new Account():existing;
        PanelUi.Sheet s=u.new Sheet(create?"添加账号":"编辑账号");
        protect(s);
        LinearLayout b=s.body;
        EditText name=u.field(b,"名称","例如  主账号",old.name,false);
        EditText url=address(b,create?"https://":old.baseUrl);
        TextView notice=u.text("更换网站会清空旧凭据、自动请求和历史记录，请重新填写。",12,u.orange);
        u.add(b,notice,8);notice.setVisibility(GONE);
        Picker mode=new Picker(b,"签到方式",old.mechanism,STRATEGIES,MODES);
        Picker method=new Picker(b,"登录方式",old.loginMethod,METHODS,LABELS);
        LinearLayout passwords=u.column(),tokens=u.column(),sessions=u.column();
        for(LinearLayout group:new LinearLayout[]{passwords,tokens,sessions})u.add(b,group,14);
        EditText user=u.field(passwords,"用户名或邮箱","登录名",old.username,false);
        String keep="已保存，留空保留";
        EditText pass=u.field(passwords,"密码",!old.password.isEmpty()?keep:"请输入密码","",true);
        EditText token=u.field(tokens,"访问令牌",!old.accessToken.isEmpty()?keep:"Access Token","",true);
        EditText cookie=u.field(sessions,"本站会话",!old.sessionCookie.isEmpty()?keep:"仅用于本站的登录会话","",true);
        method.changed=()->{
            boolean use=!mode.key.equals("visit");
            passwords.setVisibility(use&&method.key.equals("password")?VISIBLE:GONE);
            tokens.setVisibility(use&&method.key.equals("access_token")?VISIBLE:GONE);
            sessions.setVisibility(use&&method.key.equals("session")?VISIBLE:GONE);
        };
        mode.changed=method.changed;
        method.changed.run();
        EditText uid=u.field(b,"用户 ID（可选）","部分站点需要数字 ID",old.apiUser,false);
        EditText after=u.field(b,"每日签到时间（可选）","如 09:10，使用手机时区",old.checkinAfter,false);
        CheckBox on=u.check("启用自动签到",old.enabled);u.add(b,on,8);
        LinearLayout advanced=u.column();
        Button more=u.plain("展开高级设置",()->{});
        u.add(b,more,4);u.add(b,advanced,0);advanced.setVisibility(GONE);
        more.setOnClickListener(v->{
            boolean open=advanced.getVisibility()!=VISIBLE;
            advanced.setVisibility(open?VISIBLE:GONE);more.setText(open?"收起高级设置":"展开高级设置");
        });
        Picker kind=new Picker(advanced,"接口类型",old.backend,BACKENDS,KINDS);
        EditText model=u.field(advanced,"模型监测 Key（可选）",!old.modelKey.isEmpty()?keep:"使用站点的模型列表接口","",true);
        CheckBox forget=u.check("移除已保存的监测 Key",false);u.add(advanced,forget,6);
        forget.setVisibility(old.modelKey.isEmpty()?GONE:VISIBLE);
        if(!create)u.watch(url,()->{
            boolean changed=true;
            try{changed=!Rules.inputOrigin(value(url)).equals(old.baseUrl);}catch(IllegalArgumentException ignored){}
            notice.setVisibility(changed?VISIBLE:GONE);
            if(changed){
                uid.setText("");user.setText("");pass.setText("");token.setText("");cookie.setText("");model.setText("");
                pass.setHint("请输入新密码");token.setHint("请输入新令牌");cookie.setHint("请输入新会话");model.setHint("可选");
            }
        });
        s.cancel("取消");
        s.foot(u.primary("保存",()->{
            try{
                String base=Rules.inputOrigin(value(url));
                boolean same=!create && base.equals(old.baseUrl);
                Account a=same?store.find(old.id):new Account();
                if(a==null)throw new IllegalStateException("该账号已被删除");
                if(same&&(!old.baseUrl.equals(a.baseUrl)||old.revision!=a.revision))
                    throw new IllegalStateException("账号已更新，请重新打开编辑");
                if(!create && !same){
                    a.id=old.id;a.revision=old.revision;a.avatarColor=old.avatarColor;a.avatarShape=old.avatarShape;
                }
                a.name=value(name);a.baseUrl=base;a.mechanism=mode.key;a.backend=kind.key;
                if(names(a.id).contains(a.name))throw new IllegalArgumentException("账号名称已存在");
                a.checkinAfter=value(after);a.enabled=on.isChecked();a.loginMethod=method.key;
                boolean password=method.key.equals("password"),access=method.key.equals("access_token");
                boolean keepLogin=same && method.key.equals(old.loginMethod)
                        && (password?value(user).equals(old.username)&&pass.length()==0:
                            access?token.length()==0:cookie.length()==0);
                if(!keepLogin){
                    a.username=password?value(user):"";a.password=password?pass.getText().toString():"";
                    a.accessToken=access?value(token):"";a.sessionCookie=method.key.equals("session")?value(cookie):"";
                    a.autoRecover=false;
                    if(same)Rules.resetIdentity(a);
                }
                if(keepLogin&&!value(uid).equals(old.apiUser))Rules.resetIdentity(a);
                a.apiUser=value(uid);
                if(forget.isChecked() || model.length()>0){
                    a.modelKey=forget.isChecked()?"":value(model);a.models="{}";a.monitorAt="";
                }
                Rules.validate(a);
                if(create)store.insert(Collections.singletonList(a));
                else if(!store.save(a))throw new IllegalStateException("账号已更新，请重新打开编辑");
                saved(s,create?"已添加账号":"更改已保存");
            } catch(IllegalArgumentException|IllegalStateException e){s.fail(e.getMessage());}
        }));
        s.show();
    }
    void batch(){
        PanelUi.Sheet s=u.new Sheet("批量添加同站账号");
        protect(s);
        LinearLayout b=s.body;
        EditText url=address(b,"https://");
        Picker method=new Picker(b,"登录方式","password",METHODS,LABELS);
        EditText prefix=u.field(b,"名称前缀（可选）","例如  站点 A", "",false);
        LinearLayout passwords=u.column();u.add(b,passwords,12);
        EditText shared=u.field(passwords,"共用密码（可选）","填写后每行可只写用户名","",true);
        CheckBox suffix=u.check("名称追加用户名前 3 位",false);u.add(passwords,suffix,4);
        TextView guide=u.text("",13,u.soft);u.add(b,guide,12);
        EditText rows=u.input("粘贴账号列表","",true);
        rows.setSingleLine(false);
        rows.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_MULTI_LINE|InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        rows.setMinLines(4);rows.setMaxLines(9);rows.setGravity(Gravity.TOP|Gravity.START);
        u.add(b,rows,6);
        rows.setImeOptions(rows.getImeOptions()|android.view.inputmethod.EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        Runnable separator=()->{
            rows.requestFocus();
            int start=Math.max(0,rows.getSelectionStart()),end=Math.max(0,rows.getSelectionEnd());
            rows.getText().replace(Math.min(start,end),Math.max(start,end),"\t");
            rows.setSelection(Math.min(start,end)+1);
        };
        rows.setOnKeyListener((v,key,event)->{
            if(key!=KeyEvent.KEYCODE_TAB||event.isShiftPressed())return false;
            if(event.getAction()==KeyEvent.ACTION_DOWN)separator.run();
            return true;
        });
        u.add(b,u.plain("插入分列符（Tab）",separator),4);
        method.changed=()->{
            boolean password=method.key.equals("password");
            passwords.setVisibility(password?VISIBLE:GONE);
            String hint=password?"名称、用户名、密码，或用户名、密码。使用共用密码时填用户名，或名称、用户名。":
                    method.key.equals("session")?"名称、本站会话":"名称、访问令牌、本站会话（可选）";
            guide.setText("每行一个账号，用制表符分列。\n".concat(hint));
        };
        method.changed.run();
        EditText after=u.field(b,"每日签到时间（可选）","例如 09:10","",false);
        Picker kind=new Picker(b,"接口类型","auto",BACKENDS,KINDS);
        CheckBox enabled=u.check("启用自动签到",true);u.add(b,enabled,8);
        s.cancel("取消");
        s.foot(u.primary("导入",()->{
            try{
                List<Account> added=Rules.batch(value(url),kind.key,method.key,rows.getText().toString(),
                        shared.getText().toString(),value(prefix),suffix.isChecked(),value(after),names(-1));
                for(Account a:added)a.enabled=enabled.isChecked();
                store.insert(added);saved(s,"已添加 "+added.size()+" 个账号");
            }catch(IllegalArgumentException|IllegalStateException e){s.fail(e.getMessage());}
        }));
        s.show();
    }
}
