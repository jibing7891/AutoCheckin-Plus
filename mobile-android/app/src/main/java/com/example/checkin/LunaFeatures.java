package com.example.checkin;

import java.time.*;
import java.util.*;
import org.json.JSONObject;
import com.example.checkin.AccountStore.Account;
import com.example.checkin.SiteHttp.Issue;
import static com.example.checkin.MobileFeatureClient.*;

/** Response fields and time zone follow panel/luna_cards.py, luna_pot.py and luna_lasso.py. */
final class LunaFeatures {
    private static final String BASE="/api/v1/user/", CARDS_PATH=BASE+"card-draw",
            GAMES=BASE+"community-games/", ZONE="?timezone=Asia%2FShanghai";
    interface Reserve {void save() throws Exception;}
    private final CheckinClient c;
    private final Account a;
    private final Reserve reserve;
    LunaFeatures(CheckinClient client,Reserve reserve){c=client;a=c.a;this.reserve=reserve;}
    static boolean due(Account a,int kind,OffsetDateTime now){
        if(!a.enabled||!Rules.LUNA.equals(a.baseUrl))return false;
        String day=now.atZoneSameInstant(Rules.CHINA).toLocalDate().toString();
        if(kind==ENTER)return a.lunaPotEnabled&&!a.potRound.equals(day);
        if(!a.luckyAutoDrawEnabled||a.drawDay.equals(day))return false;
        try{return a.checkinAfter.isEmpty()||!now.toLocalTime().isBefore(LocalTime.parse(a.checkinAfter));}
        catch(DateTimeException invalid){return false;}
    }
    private double number(JSONObject obj,String key)throws Exception{
        double n=obj.getDouble(key);
        if(!(obj.opt(key) instanceof Number)||!Double.isFinite(n)||n<0)throw new Issue("站点数据不完整，请到官网核对");
        return n;
    }
    private int count(JSONObject obj,String key)throws Exception{
        double n=number(obj,key);
        if(n!=(int)n)throw new Issue("次数无效");
        return (int)n;
    }
    private static ZonedDateTime drawTime(Object value){
        if(value instanceof Number)return Instant.ofEpochMilli(((Number)value).longValue()).atZone(Rules.CHINA);
        try{return OffsetDateTime.parse(value.toString()).atZoneSameInstant(Rules.CHINA);}
        catch(DateTimeException local){return LocalDateTime.parse(value.toString()).atZone(Rules.CHINA);}
    }
    String action(int kind)throws Exception{
        if(!Rules.LUNA.equals(c.base))throw new Issue("仅适用于露娜官网");
        String day=LocalDate.now(Rules.CHINA).toString();
        if(kind==LASSO){
            JSONObject status=CheckinClient.data(c.get(GAMES+"lasso"+ZONE));
            return "剩余 "+count(status,"remaining")+" 次"+(status.has("reward")?" · 奖励 "+number(status,"reward"):"");
        }
        if(kind==CARDS||kind==DRAW){
            JSONObject state=CheckinClient.data(c.get(CARDS_PATH+ZONE));
            int left=count(state,"draws_available");
            double balance=number(state,"balance"),cost=number(state,"cost");
            if(kind==CARDS)return "剩余 "+left+" 次 · 每次消耗 "+cost+" · 免费额度 "+balance;
            if(left<1||balance<cost)throw new Issue("次数或免费额度不足");
            if(day.equals(a.drawDay))throw new Issue("今日已提交过抽卡，请到官网查看结果");
            a.drawDay=day;reserve.save();
            JSONObject receipt=CheckinClient.data(c.call(CARDS_PATH,true,null));
            String reward=receipt.has("reward")?" · 奖励 "+number(receipt,"reward"):"";
            if(receipt.has("balance"))a.quota=number(receipt,"balance");
            return "已提交抽卡"+reward;
        }
        if(kind!=POT&&kind!=ENTER)throw new Issue("不支持该操作");
        JSONObject round=CheckinClient.data(c.get(GAMES+"pot"));
        ZonedDateTime at=drawTime(round.get("draw_at"));
        String roundDay=at.toLocalDate().toString();
        String status=round.getString("status");
        int entries=count(round,"my_entry_count");
        if(kind==POT){
            String state=status.equals("open")?"进行中":status.equals("drawn")?
                    (round.optBoolean("i_won")?"已中奖":"已开奖"):"已封盘";
            return state+" · 已参与 "+entries+" 次\n开奖时间 "+at.toLocalDateTime().toString().replace('T',' ')+"（北京时间）";
        }
        if(!status.equals("open")||!roundDay.equals(day)||!at.isAfter(ZonedDateTime.now(Rules.CHINA)))
            throw new Issue("当前没有今日可参与的轮次");
        if(entries>0||roundDay.equals(a.potRound))throw new Issue("本轮已参与或已提交，请到官网核对");
        a.potRound=roundDay;reserve.save();
        JSONObject receipt=CheckinClient.data(c.call(GAMES+"pot",true,null));
        if(count(receipt,"my_entry_count")<1||!drawTime(receipt.get("draw_at")).isEqual(at))
            throw new Issue("未确认本轮结果，请到官网核对");
        return "已参与 "+roundDay+" 的聚宝盆";
    }
}
