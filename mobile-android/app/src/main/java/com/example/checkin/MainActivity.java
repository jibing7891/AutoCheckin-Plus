package com.example.checkin;

import android.app.*;
import android.content.*;
import android.content.res.Configuration;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.view.*;
import android.widget.*;
import java.util.*;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import java.util.function.Consumer;
import com.example.checkin.AccountStore.Account;
import static android.view.View.*;
import static android.view.ViewGroup.LayoutParams.*;

public final class MainActivity extends Activity {
    PanelUi u;
    AccountStore store;
    AccountForms forms;
    private AccountCards cards;
    private FeatureSheets sheets;
    private final Set<Long> selected=new LinkedHashSet<>(), expanded=new HashSet<>();
    private List<Account> all=new ArrayList<>();
    private final List<Account> visible=new ArrayList<>();
    private final List<Button> features=new ArrayList<>();
    private TextView summary, selection;
    private EditText search;
    private CheckBox select;
    private Button check,refresh,remove,clear,options;
    private LinearLayout empty;
    private ListView list;
    private boolean busy;
    private int revision;
    private final Handler main=new Handler(Looper.getMainLooper());
    private static final ExecutorService READER=Executors.newSingleThreadExecutor();
    private final Runnable update=this::reload;
    private final SharedPreferences.OnSharedPreferenceChangeListener observer=(prefs,key)->{
        if("items".equals(key)){
            main.removeCallbacks(update);
            main.postDelayed(update,220);
        }
    };

    @Override protected void onCreate(Bundle state){
        int theme=getPreferences(0).getInt("theme",0);
        boolean systemDark=(getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK)
                ==Configuration.UI_MODE_NIGHT_YES;
        boolean dark=theme==2 || theme==0 && systemDark;
        setTheme(dark?R.style.Theme_CheckinDark:R.style.Theme_CheckinMobile);
        super.onCreate(state);
        u=new PanelUi(this,dark);
        try{store=new AccountStore(this);}
        catch(IllegalStateException e){
            u.message("无法打开账号库",e.getMessage()+"，请解锁手机后重开应用。");return;
        }
        forms=new AccountForms(this);
        cards=new AccountCards(this);
        sheets=new FeatureSheets(this);
        if(state!=null){
            for(long id:state.getLongArray("selected"))selected.add(id);
            for(long id:state.getLongArray("expanded"))expanded.add(id);
        }
        build(theme,systemDark);
        if(state!=null)search.setText(state.getString("query",""));
        PanelJob.schedule(this);
    }
    @Override protected void onSaveInstanceState(Bundle out){
        super.onSaveInstanceState(out);
        out.putLongArray("selected",selected.stream().mapToLong(Long::longValue).toArray());
        out.putLongArray("expanded",expanded.stream().mapToLong(Long::longValue).toArray());
        out.putString("query",search==null?"":search.getText().toString());
    }
    @Override protected void onStart(){
        super.onStart();
        if(store==null)return;
        getSharedPreferences("accounts",0).registerOnSharedPreferenceChangeListener(observer);
        reload();
    }
    @Override protected void onStop(){
        getSharedPreferences("accounts",0).unregisterOnSharedPreferenceChangeListener(observer);
        main.removeCallbacks(update);
        super.onStop();
    }
    @Override protected void onDestroy(){
        revision++;
        super.onDestroy();
    }
    boolean alive(){return !isFinishing()&&!isDestroyed();}
    void reload(){
        main.removeCallbacks(update);
        int generation=++revision;
        READER.execute(()->{
            try{
                List<Account> result=store.list();
                main.post(()->{
                    if(!alive()||generation!=revision)return;
                    all=result;
                    Set<Long> ids=new HashSet<>();
                    for(Account a:all)ids.add(a.id);
                    expanded.retainAll(ids);selected.retainAll(ids);
                    cards.colors(all);
                    render();
                });
            }catch(IllegalStateException e){
                main.post(()->{if(alive()&&revision==generation)u.message("账号读取失败",e.getMessage());});
            }
        });
    }
    private void build(int mode,boolean systemDark){
        LinearLayout page=u.column();
        page.setBackgroundColor(u.page);
        page.setFocusableInTouchMode(true);
        if(Build.VERSION.SDK_INT>=30)getWindow().setDecorFitsSystemWindows(false);
        if(Build.VERSION.SDK_INT>=30){
            page.setOnApplyWindowInsetsListener((v,insets)->{
                android.graphics.Insets p=insets.getInsets(WindowInsets.Type.systemBars()|
                        WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
                v.setPadding(p.left,p.top,p.right,p.bottom);
                return insets;
            });
        }else if(!u.dark){
            getWindow().getDecorView().setSystemUiVisibility(SYSTEM_UI_FLAG_LIGHT_STATUS_BAR|SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        }
        LinearLayout top=u.column();u.pad(top,16,0);
        page.addView(top,u.fill());u.gap(top,14);
        LinearLayout header=u.row();
        if(!u.compact){
            ImageView logo=new ImageView(this);logo.setImageResource(R.drawable.ic_launcher);
            header.addView(logo,u.square(40));u.gap(header,9);
        }
        LinearLayout heading=u.column();
        heading.addView(u.title("自动签到",20));
        summary=u.text("正在读取账号",12,u.muted);
        u.add(heading,summary,2);
        header.addView(heading,u.flex());
        int[] icons={R.drawable.ic_system,R.drawable.ic_sun,R.drawable.ic_moon};
        ImageButton theme=new ImageButton(this);
        theme.setContentDescription("切换主题");
        theme.setImageDrawable(u.icon(icons[mode],u.soft,20));
        theme.setBackground(u.round(u.field,12,0));
        theme.setOnClickListener(v->u.choose("主题",new String[]{"跟随系统  ·  当前"+(systemDark?"暗色":"亮色"),"亮色","暗色"},mode,i->{
            if(mode==i)return;
            getPreferences(0).edit().putInt("theme",i).apply();recreate();
        }));
        header.addView(theme,u.square(40));u.gap(header,8);
        Button add=u.primary("＋ 添加账号",()->forms.edit(null));u.pad(add,12,8);header.addView(add);
        top.addView(header,u.fill());

        LinearLayout shortcuts=u.row();
        int[] symbols={R.drawable.ic_bell,R.drawable.ic_models,R.drawable.ic_clock};
        for(int i=0;i<3;i++){
            int kind=i;
            Button b=u.action("",u.surface,u.ink,()->sheets.history(kind,all));
            b.setBackground(u.round(u.surface,12,u.edge));
            u.withIcon(b,symbols[i],u.blue);
            features.add(b);
            if(i>0)u.gap(shortcuts,8);
            shortcuts.addView(b,u.flex());
        }
        u.add(top,shortcuts,16);
        LinearLayout filter=u.row();
        search=u.input("搜名称或网站","",false);
        search.setImeOptions(android.view.inputmethod.EditorInfo.IME_ACTION_SEARCH);
        search.setCompoundDrawables(u.icon(R.drawable.ic_search,u.muted,18),null,null,null);
        search.setCompoundDrawablePadding(u.dp(6));
        search.setOnFocusChangeListener((v,focus)->v.setBackground(u.round(u.surface,12,focus?u.blue:u.edge)));
        search.setBackground(u.round(u.surface,12,u.edge));
        search.setOnEditorActionListener((v,action,event)->{hideKeyboard();return true;});
        filter.addView(search,u.flex());u.gap(filter,8);
        Button batch=u.normal("批量添加",forms::batch);
        if(!u.compact)u.withIcon(batch,R.drawable.ic_batch,u.soft);
        batch.setMinHeight(u.dp(44));filter.addView(batch);
        u.add(top,filter,12);

        LinearLayout meta=u.row();
        select=u.check("",false);
        select.setOnClickListener(v->{
            selected.clear();if(select.isChecked())for(Account a:visible)selected.add(a.id);
            render();
        });
        meta.addView(select);
        selection=u.text("",12,u.muted);selection.setGravity(Gravity.END);meta.addView(selection,u.flex());
        clear=u.plain("清空",()->{selected.clear();render();});meta.addView(clear);
        options=u.action("后台设置",0,u.muted,this::settings);options.setTextSize(12);meta.addView(options);
        u.add(top,meta,2);
        list=new ListView(this);
        list.setDivider(null);list.setSelector(android.R.color.transparent);
        list.setAdapter(adapter);list.setClipToPadding(false);u.pad(list,14,2);
        list.setOnScrollListener(new AbsListView.OnScrollListener(){
            public void onScroll(AbsListView v,int a,int b,int c){}
            public void onScrollStateChanged(AbsListView v,int state){
                if(state==SCROLL_STATE_TOUCH_SCROLL && search.hasFocus())hideKeyboard();
            }
        });
        page.addView(list,new LinearLayout.LayoutParams(MATCH_PARENT,0,1));
        empty=u.column();empty.setGravity(Gravity.CENTER);u.pad(empty,20,10);
        page.addView(empty,new LinearLayout.LayoutParams(MATCH_PARENT,0,1));
        list.setEmptyView(empty);
        LinearLayout bottom=u.row();bottom.setBackgroundColor(u.surface);bottom.setElevation(u.dp(5));u.pad(bottom,16,12);
        refresh=u.normal("刷新全部余额",()->runList(all,MobileFeatureClient.BALANCE));
        refresh.setContentDescription("刷新全部余额");u.withIcon(refresh,R.drawable.ic_refresh,u.soft);
        refresh.setMinHeight(u.dp(44));bottom.addView(refresh);
        remove=u.action("删除",u.redBg,u.red,()->delete(new HashSet<>(selected)));
        remove.setMinHeight(u.dp(44));bottom.addView(remove);u.gap(bottom,8);
        check=u.primary("全部签到",()->runList(Rules.targets(all,visible,selected),MobileFeatureClient.CHECK));
        check.setMinHeight(u.dp(44));bottom.addView(check,u.flex());page.addView(bottom,u.fill());
        setContentView(page);
        if(Build.VERSION.SDK_INT>=30){
            int light=WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS|WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
            getWindow().getInsetsController().setSystemBarsAppearance(u.dark?0:light,light);
        }
        u.watch(search,()->{render();list.setSelection(0);});
        render();
    }
    private void settings(){
        PanelUi.Sheet s=u.new Sheet("后台设置");
        CheckBox active=u.check("定期检查已启用的账号",PanelJob.enabled(this));
        s.body.addView(active);
        u.add(s.body,u.text("手机联网时，系统约每 15 分钟检查一次。签到按手机时区每天成功一次，失败后间隔 15、30、60、120 分钟重试。省电模式或强制停止可能延迟执行。",14,u.soft),8);
        CheckBox monitor=u.check("定期检查公告、模型和 12ZX",PanelJob.monitors(this));
        u.add(s.body,monitor,12);
        u.add(s.body,u.text("同站公告只检查一次。12ZX 每 6 小时检查一次。关闭后台后，自动请求和站点任务也会暂停。",13,u.muted),4);
        boolean allowed=getSystemService(NotificationManager.class).areNotificationsEnabled();
        u.add(s.body,u.normal(allowed?"管理结果通知":"开启结果通知",()->{
            if(!allowed&&Build.VERSION.SDK_INT>=33)requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS},7);
            else startActivity(new Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                    .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE,getPackageName()));
            s.dismiss();
        }),16);
        s.cancel("取消");s.foot(u.primary("保存",()->{
            PanelJob.configure(this,active.isChecked(),monitor.isChecked());
            s.dismiss();render();toast("后台设置已保存");
        }));s.show();
    }
    private void hideKeyboard(){
        getSystemService(android.view.inputmethod.InputMethodManager.class).hideSoftInputFromWindow(search.getWindowToken(),0);
        search.clearFocus();
    }
    private void render(){
        String query=PanelUi.value(search).toLowerCase(Locale.ROOT);
        visible.clear();
        int enabled=0,checked=0;
        int[] counts=new int[3];
        Set<String> sites=new HashSet<>();
        for(Account a:all){
            if(a.enabled)enabled++;
            if(sites.add(a.baseUrl))counts[0]+=Monitor.count(a.news);
            counts[1]+=Monitor.count(a.models);
            if(a.renewalInfo.startsWith("需关注"))counts[2]++;
            if(a.name.toLowerCase(Locale.ROOT).contains(query)||a.baseUrl.toLowerCase(Locale.ROOT).contains(query)){
                visible.add(a);if(selected.contains(a.id))checked++;
            }
        }
        String[] labels={"站点公告","模型监测","12ZX"};
        for(int i=0;i<3;i++){
            Button b=features.get(i);
            String shortName=i==0?"公告":i==1?"模型":labels[i];
            b.setText((u.compact||counts[i]>0?shortName:labels[i])+(counts[i]>0?" "+Math.min(99,counts[i]):""));
            b.setTextColor(counts[i]>0?u.blue:u.ink);
        }
        summary.setText("共 "+all.size()+" 个 · 启用 "+enabled+" 个");
        boolean picking=!selected.isEmpty();
        select.setText((query.isEmpty()?"全选":"全选当前")+" ("+visible.size()+")");
        select.setChecked(checked>0&&checked==visible.size());
        u.enable(select,!visible.isEmpty()&&!busy);
        selection.setText(picking?"已选 "+selected.size()+(selected.size()>checked?" · 筛选外 "+(selected.size()-checked):""):"");
        clear.setVisibility(picking?VISIBLE:GONE);options.setVisibility(picking?GONE:VISIBLE);
        options.setText(PanelJob.enabled(this)?"后台设置":"后台已暂停");
        remove.setVisibility(picking?VISIBLE:GONE);
        refresh.setText(picking?"":u.compact?"全部余额":"刷新全部余额");
        refresh.setMinimumWidth(u.dp(44));
        remove.setText("删除 ("+selected.size()+")");
        int targetCount=Rules.targets(all,visible,selected).size();
        if(!busy)check.setText(picking?"签到选中 ("+targetCount+")":query.isEmpty()?"全部签到":"签到筛选结果 ("+targetCount+")");
        u.enable(check,!busy&&targetCount>0);u.enable(refresh,!busy&&!all.isEmpty());
        u.enable(remove,!busy);u.enable(clear,!busy);
        adapter.notifyDataSetChanged();
        if(visible.isEmpty()){
            boolean first=all.isEmpty();
            empty.removeAllViews();
            ImageView image=u.glyph(first?R.drawable.ic_calendar:R.drawable.ic_search,u.blue,32);
            image.setBackground(u.round(u.blueBg,22,0));u.pad(image,17,17);
            empty.addView(image,u.square(68));u.gap(empty,16);
            empty.addView(u.title(first?"还没有账号":"没有匹配的账号",18));u.gap(empty,7);
            TextView note=u.text(first?"添加第一个站点，开始每日自动签到":"换个名称或网站试试",14,u.muted);
            note.setGravity(Gravity.CENTER);empty.addView(note);u.gap(empty,12);
            empty.addView(u.plain(first?"＋ 添加账号":"清空搜索",()->{if(first)forms.edit(null);else search.setText("");}));
        }
    }
    private final BaseAdapter adapter=new BaseAdapter(){
        public int getCount(){return visible.size();}
        public Account getItem(int i){return visible.get(i);}
        public long getItemId(int i){return getItem(i).id;}
        public boolean hasStableIds(){return true;}
        public boolean isEnabled(int i){return false;}
        public boolean areAllItemsEnabled(){return false;}
        public View getView(int i,View old,ViewGroup parent){
            Account a=getItem(i);
            return cards.build(a,i,visible.size(),selected.contains(a.id),expanded.contains(a.id),busy);
        }
    };
    void toggle(long id,boolean expand){
        Set<Long> set=expand?expanded:selected;
        if(!set.remove(id))set.add(id);
        render();
    }
    void swap(long id,int neighbor){
        if(neighbor<0||neighbor>=visible.size())return;
        store.swap(id,visible.get(neighbor).id);reload();
        list.postDelayed(()->list.smoothScrollToPosition(neighbor),200);
    }
    void change(Account a,Consumer<Account> update){
        Account current=store.find(a.id);
        if(current==null||!current.baseUrl.equals(a.baseUrl)){toast("账号已变更，请重试");return;}
        update.accept(current);
        if(!store.save(current))toast("账号已更新，请重试");
        reload();
    }
    void delete(HashSet<Long> ids){
        if(ids.isEmpty())return;
        StringBuilder names=new StringBuilder();
        for(Account a:all)if(ids.contains(a.id))names.append("\n").append(a.name);
        u.confirm("删除 "+ids.size()+" 个账号","将一并删除以下账号的本机凭据和记录，无法恢复。\n"+names,
                "确认删除",true,()->{store.remove(ids);reload();});
    }
    void open(Account a,String path){
        try{startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(Rules.origin(a.baseUrl)+path)));}
        catch(ActivityNotFoundException|IllegalArgumentException e){toast("无法打开官网，请检查网址和浏览器");}
    }
    void more(Account a){sheets.site(a);}
    void chat(Account a){sheets.chat(a);}
    void runOne(Account a,int kind){
        if(kind==MobileFeatureClient.CHECK&&"visit".equals(a.mechanism)){open(a,"");return;}
        runList(Collections.singletonList(a),kind);
    }
    void runList(List<Account> source,int kind){
        if(busy){toast("请等待当前任务结束");return;}
        List<Account> targets=MobileFeatureClient.targets(source,kind);
        if(targets.isEmpty()){toast("没有可执行的账号");return;}
        busy=true;hideKeyboard();check.setText("处理中 0/"+targets.size());render();
        MobileFeatureClient.run(store,targets,kind,(n,total)->{
            if(alive())check.setText("处理中 "+n+"/"+total);
        },result->{
            if(!alive())return;
            busy=false;render();reload();
            if(targets.size()==1||result.failed>0)u.message(MobileFeatureClient.title(kind),result.details.toString().trim());
            else toast(result.summary());
        });
    }
    void toast(String text){if(alive())Toast.makeText(this,text,Toast.LENGTH_SHORT).show();}
}
