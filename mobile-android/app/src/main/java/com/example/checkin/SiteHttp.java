package com.example.checkin;

import org.json.JSONObject;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;

interface SiteHttp {
    final class Issue extends IOException {
        final int status;
        Issue(String message) { this(0,message); }
        Issue(int code, String message) {super(message);status=code;}
        boolean missing(){return status==404 || status==405;}
    }
    final class Reply {
        final JSONObject body;
        final String cookie;
        Reply(JSONObject body,String cookie){this.body=body;this.cookie=cookie;}
    }
    Reply send(String base,String path,boolean post,JSONObject body,Map<String,String> headers) throws Exception;

    static String error(Exception e) {
        if(e instanceof Issue) return e.getMessage();
        if(e instanceof SocketTimeoutException) return "连接超时，操作结果待确认";
        if(e instanceof javax.net.ssl.SSLException) return "HTTPS 证书或连接验证失败";
        if(e instanceof IOException) return "网络连接失败，请检查网址和网络";
        return "站点返回的格式不受支持";
    }

    final class Direct implements SiteHttp {
        public Reply send(String base,String path,boolean post,JSONObject body,Map<String,String> headers) throws Exception {
            URL url=new URL(Rules.origin(base)+path);
            HttpsURLConnection conn=(HttpsURLConnection)url.openConnection();
            try {
                conn.setInstanceFollowRedirects(false);
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(path.endsWith("/responses")?60000:15000);
                conn.setUseCaches(false);
                conn.setRequestMethod(post?"POST":"GET");
                conn.setRequestProperty("Accept","application/json");
                for (Map.Entry<String,String> entry:headers.entrySet())
                    conn.setRequestProperty(entry.getKey(),entry.getValue());
                if(post){
                    byte[] bytes=body==null?new byte[0]:body.toString().getBytes(StandardCharsets.UTF_8);
                    if(body!=null) conn.setRequestProperty("Content-Type","application/json; charset=utf-8");
                    conn.setDoOutput(true);
                    conn.setFixedLengthStreamingMode(bytes.length);
                    try(OutputStream os=conn.getOutputStream()){os.write(bytes);}
                }
                int code=conn.getResponseCode();
                if("challenge".equals(conn.getHeaderField("cf-mitigated")))
                    throw new Issue("需要在官网完成人机验证");
                if(code<200||code>=300) throw new Issue(code,code==401?"登录已失效，请更新凭据":
                        code==403?"站点拒绝访问，请检查权限或在官网验证":
                        code>=300&&code<400?"站点返回重定向，请核对网址":"站点返回 HTTP "+code);
                JSONObject response;
                try(InputStream stream=conn.getInputStream(); ByteArrayOutputStream buf=new ByteArrayOutputStream()){
                    byte[] b=new byte[8192];
                    int length;
                    while((length=stream.read(b))!=-1){
                        if(buf.size()+length>4*1024*1024) throw new Issue("响应超过 4 MB");
                        buf.write(b,0,length);
                    }
                    response=new JSONObject(buf.toString("UTF-8"));
                } catch(org.json.JSONException e){throw new Issue("站点没有返回 JSON，请检查地址或官网验证要求");}
                List<String> cookies=new ArrayList<>();
                if(path.endsWith("/login")) {
                    for(Map.Entry<String,List<String>> h:conn.getHeaderFields().entrySet()){
                        if(!"Set-Cookie".equalsIgnoreCase(h.getKey())) continue;
                        for(String value:h.getValue()){
                            String pair=value.split(";",2)[0].trim();
                            if(pair.indexOf('=')>0 && !pair.endsWith("=")) cookies.add(pair);
                        }
                    }
                }
                return new Reply(response,String.join("; ",cookies));
            } finally { conn.disconnect(); }
        }
    }
}
