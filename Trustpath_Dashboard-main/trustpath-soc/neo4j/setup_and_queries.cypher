// One-time setup
CREATE CONSTRAINT account_hash IF NOT EXISTS FOR (a:Account) REQUIRE a.hash IS UNIQUE;
CREATE INDEX transfer_ts IF NOT EXISTS FOR ()-[t:TRANSFERRED]-() ON (t.ts);

// Batch job every 10 minutes: Louvain communities, written back as a node property
CALL gds.graph.project(
  'money',
  'Account',
  {TRANSFERRED: {orientation: 'UNDIRECTED', properties: 'amount'}}
);
CALL gds.louvain.write('money', {writeProperty: 'community'});
CALL gds.graph.drop('money');

// Online pass-through ring check — run per payee, result cached in Redis for 10 minutes
// Parameters: $payee (string)
MATCH (m:Account {hash: $payee})
OPTIONAL MATCH (v:Account)-[t1:TRANSFERRED]->(m)-[t2:TRANSFERRED]->(x:Account)
WHERE t1.ts >= datetime() - duration('PT24H')
  AND t2.ts > t1.ts
  AND t2.ts <= t1.ts + duration('PT60M')
WITH m,
     count(DISTINCT v) AS fast_senders,
     count(DISTINCT x) AS cash_outs,
     sum(t2.amount) AS forwarded
RETURN m.hash AS payee,
       m.age_days AS age_days,
       m.community AS community,
       fast_senders,
       cash_outs,
       forwarded,
       (fast_senders >= 3 AND cash_outs >= 1) AS passthrough_ring;
