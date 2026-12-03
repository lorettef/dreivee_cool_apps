const fs = require("node:fs");
const path = require("node:path");
const root = path.join(__dirname, "fixture");
const stamp = offset => new Date(Date.UTC(2026, 11, 6, 23, 56, offset)).toISOString().slice(0, 19).replace("T", " ");
const rows = {orders: [], feed_snapshots: [], smart_notifications: [], zone_distances: []};
const windows = [0,64,128,192,256,320,417,480,573];
const id = index => String(908070000000000000000000n + BigInt(index));
for (const [index, at] of windows.entries()) {
  const best = id(index * 3);
  const other = id(index * 3 + 1);
  rows.orders.push([best,stamp(at - 1),1,index % 2 ? 3 : 2,index === 5 ? 500 : 480 + index * 19,index === 5 ? 560 : "",210]);
  rows.orders.push([other,stamp(at - 1),2,3,75 + index,"",650]);
  rows.feed_snapshots.push([stamp(at),best+";"+other,"490;1250",1]);
  if (index === 1) {
    rows.feed_snapshots.push([stamp(at+26),best+";"+other,"120;1250",1]);
    rows.feed_snapshots.push([stamp(at+39),"","",1]);
    rows.feed_snapshots.push([stamp(at+45),best+";"+other,"120;1250",1]);
  }
  if (index === 2 || index === 6) rows.smart_notifications.push([stamp(at+1),best,160,590]);
  if (index === 4) {
    const brief = id(index * 3 + 2);
    rows.orders.push([brief,stamp(at+28),1,2,80,"",990]);
    rows.feed_snapshots.push([stamp(at+28),best+";"+other+";"+brief,"490;1250;1900",1]);
    rows.feed_snapshots.push([stamp(at+34),best+";"+other,"490;1250",1]);
  }
  rows.feed_snapshots.push([stamp(Math.min(at+53,599)),"","",1]);
}
const distances = [[0,.47,.86],[.81,0,.62],[1.23,.73,0]];
for (const [from, values] of distances.entries()) {
  for (const [to, km] of values.entries()) rows.zone_distances.push([from+1,to+1,km]);
}
const headers = {
  orders:"order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s",
  feed_snapshots:"ts,order_ids,pickup_m,driver_zone", smart_notifications:"sent_ts,order_id,pickup_m,price",
  zone_distances:"zone_a,zone_b,distance_km",
};
for (const [name, data] of Object.entries(rows)) {
  fs.writeFileSync(path.join(root,name+".csv"), [headers[name], ...data.map(row=>row.join(","))].join("\n")+"\n");
}
const commands = [
  [14,"Пропусти","decline",id(0),null], [78,"А далеко ехать?","pickup_info",id(3),null],
  [143,"Сколько заработал?","earnings",null,null], [206,"Назови первые два заказа","list_two",null,null],
  [270,"В область не беру","city_only",null,null], [335,"Предложи пятьсот пятьдесят рублей","bid",id(15),550],
  [385,"Я на месте","arrive",id(15),null], [445,"Начни поездку","start",id(15),null],
  [511,"Заверши поездку","finish",id(15),null], [555,"Пропусти оценку","skip_rating",id(15),null],
].map(([at_s,text,action,order_id,bid], index)=>({
  number:index+1,at_s,text,action,order_id,bid,prior_initiative:index<6?id(index*3):null,
}));
const expectation={start:stamp(0),end:stamp(600),windows:windows.slice(0,6).map((at_s,index)=>({at_s,id:id(index*3)})),commands};
fs.writeFileSync(path.join(__dirname,"expected.json"),JSON.stringify(expectation,null,2)+"\n");
const labels = ["order_id,useful",...rows.orders.map(row=>row[0]+","+((BigInt(row[0])-BigInt(id(0)))%3n===0n?1:0))];
fs.writeFileSync(path.join(__dirname,"synthetic-labels.csv"),labels.join("\n")+"\n");
