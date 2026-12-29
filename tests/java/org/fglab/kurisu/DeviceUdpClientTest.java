package org.fglab.kurisu;

import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;
import org.json.JSONObject;

/** Actual production UDP client over localhost sockets, not an Android/device test. */
public final class DeviceUdpClientTest {
    static final String KEY="a".repeat(64), BOOT="b".repeat(32);
    static void check(boolean value) {if(!value)throw new AssertionError();}
    static JSONObject envelope(String id,String command) {return new JSONObject().put("request_id",id).put("command",command);}
    public static void main(String[] args) throws Exception {
        final DatagramSocket server=new DatagramSocket(new InetSocketAddress("127.0.0.1",8888));
        final DatagramSocket stranger=new DatagramSocket(new InetSocketAddress("127.0.0.1",0));
        final AtomicBoolean running=new AtomicBoolean(true), mute=new AtomicBoolean(false);
        final AtomicInteger executions=new AtomicInteger();
        final AtomicBoolean dropFrames=new AtomicBoolean(false);
        final CountDownLatch frameStarted=new CountDownLatch(1);
        final List<String> wires=Collections.synchronizedList(new ArrayList<>());
        final Map<String,String> cache=new HashMap<>();
        final CountDownLatch mutedRequest=new CountDownLatch(1);
        Thread board=new Thread(()->{
            try {
                while(running.get()) {
                    byte[] buffer=new byte[4096];DatagramPacket packet=new DatagramPacket(buffer,buffer.length);server.receive(packet);
                    if(mute.get()){mutedRequest.countDown();continue;}
                    String raw=new String(packet.getData(),0,packet.getLength(),StandardCharsets.UTF_8);
                    JSONObject request=new JSONObject(raw);String id=request.getString("request_id");
                    JSONObject reply;
                    if(!request.has("command"))reply=new JSONObject().put("request_id",id).put("status","error").put("error","pairing_required").put("boot_id",BOOT);
                    else if(!KEY.equals(request.optString("token")))reply=new JSONObject().put("request_id",id).put("status","error").put("error","pairing_required");
                    else {
                        wires.add(raw);check(id.startsWith(request.getLong("seq")+"_"));check(BOOT.equals(request.getString("boot_id")));
                        if(dropFrames.get() && "frame".equals(new JSONObject(request.getString("command")).optString("cmd"))) {
                            frameStarted.countDown();continue;
                        }
                        if(!cache.containsKey(id)) {
                            executions.incrementAndGet();
                            reply=new JSONObject().put("request_id",id).put("status","ok").put("arcade",new JSONObject().put("game_id",1).put("state",1).put("score",0));
                            cache.put(id,reply.toString());
                            // Correct ID from a wrong port must not finish this connected socket.
                            byte[] forged=new JSONObject(reply.toString()).put("arcade",new JSONObject().put("score",999)).toString().getBytes(StandardCharsets.UTF_8);
                            stranger.send(new DatagramPacket(forged,forged.length,packet.getSocketAddress()));
                            byte[] wrong=new JSONObject().put("request_id","wrong").put("status","ok").toString().getBytes(StandardCharsets.UTF_8);
                            server.send(new DatagramPacket(wrong,wrong.length,packet.getSocketAddress()));
                            continue; // Lose the first genuine ACK, after executing the action once.
                        }
                        reply=new JSONObject(cache.get(id));
                    }
                    byte[] tx=reply.toString().getBytes(StandardCharsets.UTF_8);
                    server.send(new DatagramPacket(tx,tx.length,packet.getSocketAddress()));
                }
            } catch(Exception error) {if(running.get())throw new RuntimeException(error);}
        },"phase-a-fake-board");
        board.start();
        try {
            DeviceUdpClient client=new DeviceUdpClient();String id="java_request";
            String command="{\"cmd\":\"arcade\",\"action\":\"input\",\"down\":18,\"pressed\":16}";
            JSONObject result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope(id,command).toString(),150,1,id));
            check("ok".equals(result.getString("status")));check(id.equals(result.getString("request_id")));
            check(result.getJSONObject("arcade").getInt("score")==0);check(executions.get()==1);
            check(wires.size()==2 && wires.get(0).equals(wires.get(1)));
            check(DeviceUdpClient.budgetMs(1600,1)==6000);
            check(DeviceUdpClient.budgetMs(1600,2)==7600);
            long stale=System.nanoTime()-(DeviceUdpClient.QUEUE_MS+1L)*1000000L;
            result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",
                    envelope("expired",command).toString(),1600,1,"expired",stale));
            check("queue_timeout".equals(result.getString("error")));
            check(wires.size()==2 && executions.get()==1);
            int before=wires.size();
            result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope("bad","{\"cmd\":\"pair\"}").toString(),100,0,"bad"));
            check("forbidden_command".equals(result.getString("error")));check(wires.size()==before);
            result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope("bad_mask","{\"cmd\":\"arcade\",\"action\":\"input\",\"down\":\"18\",\"pressed\":16}").toString(),100,0,"bad_mask"));
            check("invalid_input".equals(result.getString("error")));check(wires.size()==before);
            result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope("bad_config","{\"cmd\":\"arcade\",\"action\":\"config\",\"sound_enabled\":true,\"sound_volume\":101}").toString(),100,0,"bad_config"));
            check("invalid_config".equals(result.getString("error")));check(wires.size()==before);
            String config="{\"cmd\":\"arcade\",\"action\":\"config\",\"sound_enabled\":true,\"sound_volume\":25,\"difficulty\":2}";
            result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope("config",config).toString(),100,1,"config"));
            check("ok".equals(result.getString("status")));check(new JSONObject(wires.get(wires.size()-1)).getString("command").equals(config));
            String[] basicCommands={
                "{\"cmd\":\"mode\",\"val\":0}","{\"cmd\":\"mode\",\"val\":17}","{\"cmd\":\"mode\",\"val\":31}",
                "{\"cmd\":\"brightness\",\"val\":0}","{\"cmd\":\"brightness\",\"val\":60}",
                "{\"cmd\":\"volume\",\"val\":0}","{\"cmd\":\"volume\",\"val\":100}",
                "{\"cmd\":\"countdown\",\"seconds\":1}","{\"cmd\":\"countdown\",\"seconds\":86400}",
                "{\"cmd\":\"stop_countdown\"}","{\"cmd\":\"pet\"}","{\"cmd\":\"kurisu\"}"
            };
            for(int i=0;i<basicCommands.length;i++) {
                String basic=basicCommands[i],callback="basic_"+i;
                int executionsBefore=executions.get(),wiresBefore=wires.size();
                result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope(callback,basic).toString(),100,1,callback));
                check("ok".equals(result.getString("status")));check(callback.equals(result.getString("request_id")));
                check(executions.get()==executionsBefore+1);check(wires.size()==wiresBefore+2);
                check(wires.get(wiresBefore).equals(wires.get(wiresBefore+1)));
                check(new JSONObject(wires.get(wiresBefore)).getString("command").equals(basic));
                check(!DeviceUdpClient.isReadOnly(envelope(callback,basic).toString()));
            }
            String[] invalidBasics={
                "{\"cmd\":\"mode\",\"val\":18}","{\"cmd\":\"mode\",\"val\":25}","{\"cmd\":\"mode\",\"val\":32}",
                "{\"cmd\":\"mode\",\"val\":-1}","{\"cmd\":\"mode\",\"val\":1.5}","{\"cmd\":\"mode\",\"val\":\"17\"}",
                "{\"cmd\":\"brightness\",\"val\":61}","{\"cmd\":\"brightness\",\"val\":-1}","{\"cmd\":\"brightness\",\"val\":true}",
                "{\"cmd\":\"volume\",\"val\":101}","{\"cmd\":\"volume\",\"val\":-1}","{\"cmd\":\"volume\",\"val\":\"70\"}",
                "{\"cmd\":\"countdown\",\"seconds\":0}","{\"cmd\":\"countdown\",\"seconds\":86401}","{\"cmd\":\"countdown\",\"seconds\":1.5}",
                "{\"cmd\":\"countdown\",\"seconds\":\"60\"}","{\"cmd\":\"countdown\"}","{\"cmd\":\"mode\",\"val\":null}",
                "{\"cmd\":\"pet\",\"enable\":true}","{\"cmd\":\"stop_countdown\",\"seconds\":10}",
                "{\"cmd\":\"brightness\",\"val\":20,\"token\":\"injected\"}","{\"cmd\":\"volume\",\"volume\":70}"
            };
            before=wires.size();
            for(int i=0;i<invalidBasics.length;i++) {
                String callback="invalid_basic_"+i;
                result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope(callback,invalidBasics[i]).toString(),100,0,callback));
                check("error".equals(result.getString("status")));check(result.getString("error").startsWith("invalid_"));check(wires.size()==before);
            }
            for(String forbidden:new String[]{"pair","mic","audio_abort","canvas","track","unknown"}) {
                String callback="forbidden_"+forbidden;
                result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope(callback,new JSONObject().put("cmd",forbidden).toString()).toString(),100,0,callback));
                check("forbidden_command".equals(result.getString("error")));check(wires.size()==before);
            }
            check(DeviceUdpClient.isReadOnly(envelope("f","{\"cmd\":\"frame\"}").toString()));
            check(!DeviceUdpClient.isReadOnly(envelope("i",command).toString()));
            dropFrames.set(true);
            DeviceUdpClient readClient=new DeviceUdpClient();AtomicReference<String> dropped=new AtomicReference<>();
            Thread read=new Thread(()->dropped.set(readClient.request("127.0.0.1",KEY,"jvm_read_client",envelope("frame","{\"cmd\":\"frame\"}").toString(),1000,0,"frame")));
            read.start();check(frameStarted.await(1,TimeUnit.SECONDS));
            result=new JSONObject(client.request("127.0.0.1",KEY,"jvm_client",envelope("control",command).toString(),100,1,"control"));
            check("ok".equals(result.getString("status")));check(read.isAlive());read.join(1500);
            check("ack_timeout".equals(new JSONObject(dropped.get()).getString("error")));
            mute.set(true);AtomicReference<String> cancelled=new AtomicReference<>();
            Thread request=new Thread(()->cancelled.set(client.request("127.0.0.1",KEY,"jvm_client",envelope("cancel",command).toString(),1000,2,"cancel")));
            request.start();check(mutedRequest.await(1,TimeUnit.SECONDS));client.interrupt();request.join(1500);
            check(!request.isAlive());check("error".equals(new JSONObject(cancelled.get()).getString("status")));
            // A follow-up read gets a single short budget even on a cold lane.
            DeviceUdpClient cold=new DeviceUdpClient();
            long probeAt=System.nanoTime();
            String probeId="late_read";
            String probeMessage=envelope(probeId,"{\"cmd\":\"status\"}").toString();
            result=new JSONObject(cold.request("127.0.0.1",KEY,"jvm_read_client",probeMessage,
                    1600,1,probeId,probeAt,true));
            check("ack_timeout".equals(result.optString("error")));
            check(System.nanoTime()-probeAt < TimeUnit.MILLISECONDS.toNanos(1250));
            System.out.println("JVM production UDP: pairing, correlated/peer-filtered ACK, identical retry, 12 basic controls, 22 invalid basic payloads, forbidden commands and lifecycle interrupt passed (loopback)");
        } finally {running.set(false);server.close();stranger.close();board.join(1500);check(!board.isAlive());}
    }
}
