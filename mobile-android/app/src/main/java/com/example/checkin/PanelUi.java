package com.example.checkin;

import android.app.*;
import android.content.res.*;
import android.graphics.*;
import android.graphics.drawable.*;
import android.text.*;
import android.view.*;
import android.widget.*;
import java.util.function.Consumer;
import static android.view.ViewGroup.LayoutParams.*;

/** Native equivalents of the shared panel's HeroUI colors, controls and scrollable dialogs. */
final class PanelUi {
    static final int PRIMARY = 0xff006fee;
    final Activity ctx;
    final boolean dark, compact;
    final int page, surface, field, flat, edge, ink, muted, soft, blue, blueBg, red, redBg, green, greenBg, orange, orangeBg;
    PanelUi(Activity activity, boolean night) {
        ctx=activity;
        dark=night;
        Configuration cfg=ctx.getResources().getConfiguration();
        compact=cfg.screenWidthDp<360 || cfg.fontScale>1.2;
        page=dark?0xff101012:0xfffafafa;
        surface=dark?0xff18181b:Color.WHITE;
        field=dark?0xff27272a:0xfff4f4f5;
        flat=dark?0xff303035:0xffeaeaec;
        edge=dark?0xff3f3f46:0xffe4e4e7;
        ink=dark?0xfff4f4f5:0xff11181c;
        muted=dark?0xffa1a1aa:0xff71717a;
        soft=dark?0xffd4d4d8:0xff52525b;
        blue=dark?0xff66aaf9:PRIMARY;
        blueBg=dark?0xff102f52:0xffdaebff;
        red=dark?0xffff729d:0xffc20e4d;
        redBg=dark?0xff49182c:0xfffee7ef;
        green=dark?0xff45d483:0xff057746;
        greenBg=dark?0xff113e2a:0xffdafbe8;
        orange=dark?0xffffc566:0xff935600;
        orangeBg=dark?0xff492f0b:0xfffef1d7;
    }
    int dp(int size){return Math.round(size*ctx.getResources().getDisplayMetrics().density);}
    LinearLayout.LayoutParams fill(){return new LinearLayout.LayoutParams(MATCH_PARENT,WRAP_CONTENT);}
    LinearLayout.LayoutParams flex(){return new LinearLayout.LayoutParams(0,WRAP_CONTENT,1);}
    LinearLayout.LayoutParams square(int n){return new LinearLayout.LayoutParams(dp(n),dp(n));}
    LinearLayout column(){
        LinearLayout box=new LinearLayout(ctx);
        box.setOrientation(LinearLayout.VERTICAL);
        return box;
    }
    LinearLayout row(){
        LinearLayout row=new LinearLayout(ctx);
        row.setGravity(Gravity.CENTER_VERTICAL);
        return row;
    }
    void gap(LinearLayout box,int n){
        boolean vertical=box.getOrientation()==LinearLayout.VERTICAL;
        box.addView(new Space(ctx),vertical?1:dp(n),vertical?dp(n):1);
    }
    void add(LinearLayout box,View child,int before){
        if(before>0)gap(box,before);
        box.addView(child,fill());
    }
    void pad(View v,int x,int y){v.setPadding(dp(x),dp(y),dp(x),dp(y));}
    GradientDrawable round(int bg,int r,int line){
        GradientDrawable g=new GradientDrawable();
        g.setColor(bg);
        g.setCornerRadius(dp(r));
        if(line!=0)g.setStroke(dp(1),line);
        return g;
    }
    TextView text(String s,int sp,int color){
        TextView t=new TextView(ctx);
        t.setText(s); t.setTextSize(sp); t.setTextColor(color);
        t.setIncludeFontPadding(false); t.setLineSpacing(dp(2),1);
        return t;
    }
    TextView title(String label,int size){
        TextView t=text(label,size,ink);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        return t;
    }
    void oneLine(TextView v){
        v.setSingleLine();v.setHorizontallyScrolling(false);
        v.setEllipsize(TextUtils.TruncateAt.END);
    }
    Drawable icon(int id,int color,int size){
        Drawable d=ctx.getDrawable(id).mutate();
        d.setTint(color);
        d.setBounds(0,0,dp(size),dp(size));
        return d;
    }
    ImageView glyph(int id,int color,int size){
        ImageView v=new ImageView(ctx);
        v.setImageDrawable(icon(id,color,size));
        v.setScaleType(ImageView.ScaleType.FIT_CENTER);
        v.setLayoutParams(square(size));
        return v;
    }
    void paint(Button b,int bg,int fg) {
        b.setTextColor(fg);
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(dark?0x26ffffff:0x16000000),
                round(bg,12,0),round(Color.WHITE,12,0)));
    }
    Button action(String label,int bg,int fg,Runnable run){
        Button b=new Button(ctx,null,0);
        b.setStateListAnimator(null);
        b.setAllCaps(false);
        b.setText(label); b.setTextSize(compact?13:14);
        b.setTypeface(Typeface.create("sans-serif-medium",Typeface.NORMAL));
        b.setGravity(Gravity.CENTER); b.setMinWidth(0); b.setMinimumWidth(0);
        b.setMinHeight(dp(40)); b.setMinimumHeight(dp(40));
        b.setIncludeFontPadding(false);
        b.setLetterSpacing(0);
        paint(b,bg,fg);
        pad(b,8,7);
        b.setOnClickListener(v->run.run());
        return b;
    }
    void enable(View v,boolean on){v.setEnabled(on);v.setAlpha(on?1f:0.5f);}
    void withIcon(TextView v,int id,int color){
        v.setCompoundDrawables(icon(id,color,compact?16:18),null,null,null);
        v.setCompoundDrawablePadding(dp(5));
    }
    LinearLayout buttons(Button... buttons){
        LinearLayout row=row();
        for(Button b:buttons){
            if(row.getChildCount()>0)gap(row,8);
            row.addView(b,flex());
        }
        return row;
    }
    Button normal(String label,Runnable run){return action(label,flat,ink,run);}
    Button primary(String label,Runnable run){return action(label,PRIMARY,Color.WHITE,run);}
    Button plain(String label,Runnable run){return action(label,0,blue,run);}
    CheckBox check(String label,boolean on){
        CheckBox c=new CheckBox(ctx); c.setText(label);
        c.setTextSize(compact?13:14); c.setTextColor(soft);
        c.setMinHeight(dp(40));c.setChecked(on);
        c.setButtonTintList(new ColorStateList(new int[][]{{android.R.attr.state_checked},{}},new int[]{blue,muted}));
        return c;
    }
    LinearLayout card(boolean selected){
        LinearLayout box=column();
        pad(box,14,12); box.setElevation(dp(1));
        box.setBackground(round(surface,16,selected?blue:edge));
        return box;
    }
    EditText input(String hint,String value,boolean secret){
        EditText e=new EditText(ctx);
        e.setSingleLine(true);
        e.setBackground(round(field,12,0));
        e.setTextColor(ink);e.setHintTextColor(muted);e.setTextSize(15);
        e.setMinHeight(dp(44));pad(e,12,10);
        e.setInputType(InputType.TYPE_CLASS_TEXT|(secret?InputType.TYPE_TEXT_VARIATION_PASSWORD:InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS));
        e.setHint(hint);e.setText(value); e.setTypeface(Typeface.DEFAULT);
        e.setOnFocusChangeListener((v,on)->v.setBackground(round(field,12,on?blue:0)));
        if(secret){e.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);e.setSaveEnabled(false);}
        return e;
    }
    EditText field(LinearLayout box,String label,String hint,String value,boolean secret){
        EditText e=input(hint,value,secret);
        e.setId(View.generateViewId());
        TextView t=text(label,13,soft); t.setLabelFor(e.getId());
        add(box,t,box.getChildCount()==0?0:14);add(box,e,5);
        return e;
    }
    static String value(EditText field){return field.getText().toString().trim();}
    void watch(EditText e,Runnable run){
        e.addTextChangedListener(new TextWatcher(){
            public void beforeTextChanged(CharSequence s,int start,int count,int after){}
            public void onTextChanged(CharSequence s,int start,int before,int count){run.run();}
            public void afterTextChanged(Editable s){}
        });
    }
    void choose(String title,String[] labels,int current,Consumer<Integer> change) {
        Sheet chooser=new Sheet(title);
        for(int i=0;i<labels.length;i++){
            int index=i;
            Button b=action(labels[i]+(i==current?"   ✓":""),i==current?blueBg:0,i==current?blue:ink,
                    ()->{chooser.dismiss();change.accept(index);});
            b.setGravity(Gravity.CENTER_VERTICAL|Gravity.START);
            pad(b,14,10);add(chooser.body,b,i==0?0:4);
        }
        chooser.cancel("取消");chooser.show();
    }
    /** Dialog with a scrollable body and a footer kept above the keyboard. */
    final class Sheet extends Dialog {
        final LinearLayout body=column(), footer=row();
        final ScrollView scroller=new ScrollView(ctx);
        final TextView error=text("",13,red);
        Sheet(String title){
            super(ctx);
            requestWindowFeature(Window.FEATURE_NO_TITLE);
            LinearLayout box=column();
            box.setBackground(round(surface,20,0));
            TextView h=title(title,18);pad(h,18,16);h.setMaxLines(2);h.setEllipsize(TextUtils.TruncateAt.END);
            box.addView(h,fill());
            body.setPadding(dp(18),dp(2),dp(18),dp(16));
            scroller.addView(body);
            box.addView(scroller,new LinearLayout.LayoutParams(MATCH_PARENT,WRAP_CONTENT,1));
            error.setVisibility(View.GONE);pad(error,18,6);box.addView(error);
            View line=new View(ctx);line.setBackgroundColor(edge);box.addView(line,MATCH_PARENT,dp(1));
            pad(footer,14,12);box.addView(footer,fill());
            setContentView(box);
            Window w=getWindow();
            w.setBackgroundDrawable(new ColorDrawable(Color.TRANSPARENT));
            w.setDimAmount(0.42f);
            w.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
            setTitle(title);
        }
        void fail(String message){error.setText(message);error.setVisibility(View.VISIBLE);}
        void foot(Button button){
            if(footer.getChildCount()>0)gap(footer,8);
            footer.addView(button,flex());
        }
        void cancel(String label){foot(normal(label,this::dismiss));}
        @Override public void show(){
            if(ctx.isFinishing()||ctx.isDestroyed())return;
            super.show();
            int width=ctx.getWindow().getDecorView().getWidth();
            if(width==0)width=ctx.getResources().getDisplayMetrics().widthPixels;
            getWindow().setLayout(Math.min(width-dp(24),dp(520)),WRAP_CONTENT);
        }
    }
    void message(String title,String message){
        Sheet s=new Sheet(title);
        TextView t=text(message,14,soft);
        t.setTextIsSelectable(true);
        s.body.addView(t,fill());s.foot(primary("知道了",s::dismiss));s.show();
    }
    void confirm(String title,String message,String label,boolean danger,Runnable run){
        Sheet s=new Sheet(title);s.body.addView(text(message,14,soft),fill());
        s.cancel("取消");s.foot(action(label,danger?0xffd31150:PRIMARY,Color.WHITE,()->{s.dismiss();run.run();}));
        s.show();
    }
}
