--------------------------- MODULE PrivateSlotSync ---------------------------
(***************************************************************************)
(* One secret (a slot) of a private group, updated concurrently by members *)
(* on different machines, with superseded rows deleted immediately, the    *)
(* removal rewrite, and sync that delivers rows, chain entries and row     *)
(* deletions in ANY order, duplicated and arbitrarily delayed.             *)
(*                                                                         *)
(* Design of record: graph://cf0d6b23-7ee (removal rewrites the group),    *)
(* graph://912cc9da-fb3 §2(h) (deletion lock), graph://bcb3e06d-a57 (the   *)
(* chain). Operator rulings 2026-11-03: a member storing a new value       *)
(* deletes the row it superseded straight away, and the chain entry stays  *)
(* as a deletion marker. Code: tools/vault/private_domain.py (_slots,       *)
(* delete_superseded, rewrite_group).                                      *)
(*                                                                         *)
(* The carried object (auto-owoib): an entry names the OBJECT it writes,   *)
(* not the secret's name. A first write mints a fresh object; every later  *)
(* write reuses the object of the writer's live value. Two machines        *)
(* first-writing concurrently therefore mint two objects for one name. A   *)
(* machine can tie an object to the name only once it has held a row of    *)
(* one of that object's entries (the name is inside the row): until then   *)
(* the object is nameless there, and its entries do not take part.         *)
(*                                                                         *)
(* Abstractions (MODEL.md, "Private slot sync"):                           *)
(* - One name (one secret). Objects are entry ids: a first write's object  *)
(*   is its own id.                                                        *)
(* - An entry is the signed group.content event; its row is the content    *)
(*   row it names. A row is <<entry, epoch>>: the rewrite's copy of an     *)
(*   entry's row under the new epoch is a second row of the same entry.    *)
(* - Entries are never deleted (deletion markers); the rewrite re-seals    *)
(*   them like rows, so they are modelled as undeletable messages.         *)
(* - The lock is the row's epoch: a tombstone is valid iff signed with the *)
(*   deletion root of the row's epoch (Tamarin models 16 and 17 prove the  *)
(*   cryptography). Honest members hold "old" and, once they know the      *)
(*   removal, "new". The attacker is the removed member C, still in the    *)
(*   organization: from the removal on it injects tombstones for any row   *)
(*   key the pool shows, signed with "old". Before the removal C is a      *)
(*   member, whose deletions are the declared non-claim R8.                *)
(* - Sync: every message ever sent may be delivered to any machine at any  *)
(*   time, any number of times, in any order. A machine that takes no step *)
(*   is offline.                                                           *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS
    Machines,           \* honest member machines
    Remover,            \* the member who removes C
    Ids,                \* entry (event) ids; their order is the id tie-break
    TS,                 \* writer clock values (only the timestamp calibration reads them)
    NoEntry,
    TieRule,            \* "height" | "ledger" | "ts"
    DeleteTieLosers,    \* a concurrent loser's row may be deleted (else only causally dominated rows)
    DeleteBeforeStore,  \* calibration: the writer deletes the superseded row before storing its new one
    CheckLock,          \* the receiver verifies a tombstone against the row's lock
    RetainLive,         \* the rewrite re-seals a live value from the member's view, not only from a stored row
    AllowRemoval        \* the scenario includes C's removal (and so the rewrite and the attacker)

Epochs == {"old", "new"}
Rows == Ids \X Epochs

VARIABLES
    written,      \* entry ids written so far
    par,          \* par[i]: the entries entry i cites (the slot's heads at its writer)
    obj,          \* obj[i]: the object entry i writes
    hgt,          \* hgt[i]: 1 + the greatest parent height (causal depth)
    ts,           \* ts[i]: the writer's clock at entry i
    ents,         \* ents[m]: entries machine m has received
    stored,       \* stored[m]: rows m stores
    dead,         \* dead[m]: rows m deleted under a verified tombstone (recorded)
    pend,         \* pend[m]: tombstones m holds for rows it has not received
    seen,         \* seen[m]: entries whose row body m has held (its view)
    knowsRm,      \* knowsRm[m]: m has received C's removal (holds the new epoch's key)
    removed,      \* the removal has been written
    sent,         \* every message ever sent
    pendingWrite, \* calibration DeleteBeforeStore: the entry a writer has not stored yet
    badDel,       \* ghost: an honest machine deleted the last row it held of its live value
    attDel        \* ghost: a receiver deleted a current-epoch row on the attacker's tombstone

vars == <<written, par, obj, hgt, ts, ents, stored, dead, pend, seen, knowsRm, removed,
          sent, pendingWrite, badDel, attDel>>

Max(S) == CHOOSE x \in S : \A y \in S : y <= x
Min(S) == CHOOSE x \in S : \A y \in S : x <= y

RECURSIVE AncOf(_, _)
AncOf(e, p) == p[e] \cup UNION {AncOf(f, p) : f \in p[e]}
Anc(e) == AncOf(e, par)

EntMsg(i)    == [t |-> "ent", i |-> i]
RowMsg(x)    == [t |-> "row", r |-> x]
TombMsg(x, l, by) == [t |-> "tomb", r |-> x, l |-> l, by |-> by]
RmMsg        == [t |-> "rm"]

Openable(m, x) == x[2] = "old" \/ knowsRm[m]

\* Entries m can fold: received with their whole ancestry.
Known(m) == {e \in ents[m] : Anc(e) \subseteq ents[m]}

Maxima(K) == {e \in K : \A f \in K : e \notin Anc(f)}

\* f ranks above e (a total order) under the height or timestamp rule.
Above(f, e) ==
    IF TieRule = "ts" THEN ts[f] > ts[e] \/ (ts[f] = ts[e] /\ f < e)
    ELSE hgt[f] > hgt[e] \/ (hgt[f] = hgt[e] /\ f < e)

\* The live entry of a set of entries.
LiveOf(K) ==
    IF K = {} THEN NoEntry
    ELSE IF TieRule = "ledger" THEN Min(Maxima(K))       \* causal maxima, lowest id
    ELSE CHOOSE e \in K : \A f \in K \ {e} : Above(e, f)

\* The objects m can tie to the name: one of their entries' rows has been held.
Named(m) == {obj[e] : e \in seen[m]}

\* The entries m can fold whose object it can name: what its view decides over.
KnownN(m) == {e \in Known(m) : obj[e] \in Named(m)}

\* An object's live entry at m, over the entries of that object it knows.
LiveIn(m, o) == LiveOf({e \in Known(m) : obj[e] = o})

\* m's live value: the greatest entry over its nameable objects (per object
\* the winner, then merged by the same order). It may be an entry whose row
\* m does not hold: the value is then pending, never an older row of it.
Live(m) == LiveOf(KnownN(m))

\* At m, entry f supersedes entry e: e is f's ancestor, or (tie-loser
\* deletion on) e loses to f under the rule.
Beats(f, e, K) ==
    /\ f # e
    /\ \/ e \in Anc(f)
       \/ /\ DeleteTieLosers
          /\ IF TieRule = "ledger" THEN e \in Maxima(K) /\ f = LiveOf(K)
             ELSE Above(f, e)

GlobalLive == LiveOf(written)

Valid(p) == ~CheckLock \/ p.l = p.r[2]

-----------------------------------------------------------------------------
Init ==
    /\ written = {}
    /\ par = [i \in Ids |-> {}]
    /\ obj = [i \in Ids |-> NoEntry]
    /\ hgt = [i \in Ids |-> 0]
    /\ ts = [i \in Ids |-> Min(TS)]
    /\ ents = [m \in Machines |-> {}]
    /\ stored = [m \in Machines |-> {}]
    /\ dead = [m \in Machines |-> {}]
    /\ pend = [m \in Machines |-> {}]
    /\ seen = [m \in Machines |-> {}]
    /\ knowsRm = [m \in Machines |-> FALSE]
    /\ removed = FALSE
    /\ sent = {}
    /\ pendingWrite = [m \in Machines |-> NoEntry]
    /\ badDel = FALSE
    /\ attDel = FALSE

(* A member stores a new value: a fresh entry citing the slot's heads it   *)
(* knows, writing the object of its live value (a fresh object, its own    *)
(* id, when it can name none), and its row under the epoch it holds (the   *)
(* old one until it has received the removal: an offline writer). Green:  *)
(* the entry and the row are stored and sent first; deleting what they     *)
(* supersede is DelSup.                                                    *)
Write(m) ==
    /\ pendingWrite[m] = NoEntry
    /\ \E i \in Ids \ written, t \in TS :
        LET ps == Maxima(Known(m))
            ep == IF knowsRm[m] THEN "new" ELSE "old"
            x  == <<i, ep>>
        IN
        /\ written' = written \cup {i}
        /\ par' = [par EXCEPT ![i] = ps]
        /\ obj' = [obj EXCEPT ![i] = IF Live(m) = NoEntry THEN i ELSE obj[Live(m)]]
        /\ hgt' = [hgt EXCEPT ![i] = IF ps = {} THEN 1 ELSE 1 + Max({hgt[p] : p \in ps})]
        /\ ts' = [ts EXCEPT ![i] = t]
        /\ IF DeleteBeforeStore
           THEN \* calibration: delete the live value's rows, store the new one later
                LET L    == Live(m)
                    olds == {y \in stored[m] : y[1] = L /\ Openable(m, y)}
                    toms == {TombMsg(y, y[2], "honest") : y \in olds}
                IN /\ stored' = [stored EXCEPT ![m] = @ \ olds]
                   /\ dead' = [dead EXCEPT ![m] = @ \cup olds]
                   /\ sent' = sent \cup toms
                   /\ pendingWrite' = [pendingWrite EXCEPT ![m] = i]
                   /\ badDel' = (badDel \/ (L # NoEntry /\ olds # {}))
                   /\ UNCHANGED <<ents, seen>>
           ELSE /\ ents' = [ents EXCEPT ![m] = @ \cup {i}]
                /\ stored' = [stored EXCEPT ![m] = @ \cup {x}]
                /\ seen' = [seen EXCEPT ![m] = @ \cup {i}]
                /\ sent' = sent \cup {EntMsg(i), RowMsg(x)}
                /\ UNCHANGED <<dead, pendingWrite, badDel>>
    /\ UNCHANGED <<pend, knowsRm, removed, attDel>>

(* Calibration only: the delayed second half of a delete-before-store write. *)
WriteStore(m) ==
    /\ pendingWrite[m] # NoEntry
    /\ LET i == pendingWrite[m]
           x == <<i, IF knowsRm[m] THEN "new" ELSE "old">>
       IN /\ ents' = [ents EXCEPT ![m] = @ \cup {i}]
          /\ stored' = [stored EXCEPT ![m] = @ \cup {x}]
          /\ seen' = [seen EXCEPT ![m] = @ \cup {i}]
          /\ sent' = sent \cup {EntMsg(i), RowMsg(x)}
    /\ pendingWrite' = [pendingWrite EXCEPT ![m] = NoEntry]
    /\ UNCHANGED <<written, par, obj, hgt, ts, dead, pend, knowsRm, removed, badDel, attDel>>

(* An honest member deletes a superseded row: one whose entry another     *)
(* entry it knows supersedes, and only while it stores a row of that      *)
(* superseding entry (so both objects are named there). Signed with the   *)
(* row's own lock.                                                        *)
DelSup(m, x) ==
    /\ x \in stored[m]
    /\ Openable(m, x)
    /\ LET e == x[1]
           K == Known(m)
       IN /\ e \in K
          /\ \E f \in K : Beats(f, e, K) /\ \E y \in stored[m] : y[1] = f /\ Openable(m, y)
          /\ badDel' = (badDel \/ (e = Live(m) /\ ~\E y \in stored[m] \ {x} : y[1] = e))
    /\ stored' = [stored EXCEPT ![m] = @ \ {x}]
    /\ dead' = [dead EXCEPT ![m] = @ \cup {x}]
    /\ sent' = sent \cup {TombMsg(x, x[2], "honest")}
    /\ UNCHANGED <<written, par, obj, hgt, ts, ents, pend, seen, knowsRm, removed, pendingWrite, attDel>>

(* The removal of C from the group, or from the organization (OQ3 = (b)): *)
(* the remover writes it (and so holds the new epoch).                     *)
Remove ==
    /\ AllowRemoval
    /\ ~removed
    /\ removed' = TRUE
    /\ knowsRm' = [knowsRm EXCEPT ![Remover] = TRUE]
    /\ sent' = sent \cup {RmMsg}
    /\ UNCHANGED <<written, par, obj, hgt, ts, ents, stored, dead, pend, seen, pendingWrite, badDel, attDel>>

(* The rewrite, copy half: a member that knows the removal re-seals a live *)
(* value under the new epoch: from a stored old row, or (RetainLive) from  *)
(* its view of an entry it has held and that nothing it knows supersedes.  *)
Copy(m, e) ==
    /\ knowsRm[m]
    /\ e \in Known(m)
    /\ <<e, "new">> \notin stored[m] \cup dead[m]
    /\ \/ <<e, "old">> \in stored[m]
       \/ RetainLive /\ e \in seen[m] /\ ~\E f \in Known(m) : Beats(f, e, Known(m))
    /\ stored' = [stored EXCEPT ![m] = @ \cup {<<e, "new">>}]
    /\ sent' = sent \cup {RowMsg(<<e, "new">>)}
    /\ UNCHANGED <<written, par, obj, hgt, ts, ents, dead, pend, seen, knowsRm, removed, pendingWrite, badDel, attDel>>

(* The rewrite, delete half: an old row whose copy this member stores. *)
DelOld(m, x) ==
    /\ knowsRm[m]
    /\ x \in stored[m]
    /\ x[2] = "old"
    /\ <<x[1], "new">> \in stored[m]
    /\ stored' = [stored EXCEPT ![m] = @ \ {x}]
    /\ dead' = [dead EXCEPT ![m] = @ \cup {x}]
    /\ sent' = sent \cup {TombMsg(x, "old", "honest")}
    /\ UNCHANGED <<written, par, obj, hgt, ts, ents, pend, seen, knowsRm, removed, pendingWrite, badDel, attDel>>

(* The removed member injects a tombstone for any row key the pool shows,  *)
(* signed with the old epoch's deletion root it still holds.              *)
Forge(x) ==
    /\ removed
    /\ RowMsg(x) \in sent
    /\ TombMsg(x, "old", "att") \notin sent
    /\ sent' = sent \cup {TombMsg(x, "old", "att")}
    /\ UNCHANGED <<written, par, obj, hgt, ts, ents, stored, dead, pend, seen, knowsRm, removed,
                   pendingWrite, badDel, attDel>>

(* Sync delivers any message ever sent, again and in any order. A row a   *)
(* recorded tombstone deleted is refused; a tombstone for a row not yet   *)
(* here is held and verified when the row arrives.                        *)
Deliver(m, msg) ==
    /\ msg \in sent
    /\ CASE msg.t = "ent" ->
              /\ ents' = [ents EXCEPT ![m] = @ \cup {msg.i}]
              /\ UNCHANGED <<stored, dead, pend, seen, knowsRm, attDel>>
         [] msg.t = "rm" ->
              /\ knowsRm' = [knowsRm EXCEPT ![m] = TRUE]
              /\ UNCHANGED <<ents, stored, dead, pend, seen, attDel>>
         [] msg.t = "row" ->
              LET x  == msg.r
                  ok == {p \in pend[m] : p.r = x /\ Valid(p)}
              IN IF x \in dead[m] \/ x \in stored[m]
                 THEN UNCHANGED <<ents, stored, dead, pend, seen, knowsRm, attDel>>
                 ELSE IF ok # {}
                 THEN /\ dead' = [dead EXCEPT ![m] = @ \cup {x}]
                      /\ attDel' = (attDel \/ (x[2] = "new" /\ \A p \in ok : p.by = "att"))
                      /\ UNCHANGED <<ents, stored, pend, seen, knowsRm>>
                 ELSE /\ stored' = [stored EXCEPT ![m] = @ \cup {x}]
                      /\ seen' = [seen EXCEPT ![m] = @ \cup {x[1]}]
                      /\ UNCHANGED <<ents, dead, pend, knowsRm, attDel>>
         [] msg.t = "tomb" ->
              LET x == msg.r IN
              IF x \in stored[m]
              THEN IF Valid(msg)
                   THEN /\ stored' = [stored EXCEPT ![m] = @ \ {x}]
                        /\ dead' = [dead EXCEPT ![m] = @ \cup {x}]
                        /\ attDel' = (attDel \/ (x[2] = "new" /\ msg.by = "att"))
                        /\ UNCHANGED <<ents, pend, seen, knowsRm>>
                   ELSE UNCHANGED <<ents, stored, dead, pend, seen, knowsRm, attDel>>
              ELSE IF x \in dead[m]
                   THEN UNCHANGED <<ents, stored, dead, pend, seen, knowsRm, attDel>>
                   ELSE /\ pend' = [pend EXCEPT ![m] = @ \cup {msg}]
                        /\ UNCHANGED <<ents, stored, dead, seen, knowsRm, attDel>>
    /\ UNCHANGED <<written, par, obj, hgt, ts, removed, sent, pendingWrite, badDel>>

Next ==
    \/ \E m \in Machines : Write(m) \/ WriteStore(m)
    \/ \E m \in Machines, x \in Rows : DelSup(m, x) \/ DelOld(m, x)
    \/ \E m \in Machines, e \in Ids : Copy(m, e)
    \/ Remove
    \/ \E x \in Rows : Forge(x)
    \/ \E m \in Machines, msg \in sent : Deliver(m, msg)

(* Fairness: sync eventually delivers every sent message to every machine,  *)
(* and every honest machine eventually takes the deletion and rewrite steps *)
(* it may. A delivery that changes nothing is a stutter, and a machine's     *)
(* state only grows (entries, held tombstones, rows moving from stored to    *)
(* dead, never back), so weak fairness of "some effective delivery" per      *)
(* machine delivers every message. Writes, the removal and the attacker are  *)
(* not fair.                                                                 *)
Fairness ==
    \A m \in Machines :
        /\ WF_vars(\E msg \in sent : Deliver(m, msg))
        /\ WF_vars(\E x \in Rows : DelSup(m, x))
        /\ WF_vars(\E x \in Rows : DelOld(m, x))
        /\ WF_vars(\E e \in Ids : Copy(m, e))

Spec == Init /\ [][Next]_vars /\ Fairness

-----------------------------------------------------------------------------
(* Safety *)

TypeOK ==
    /\ written \subseteq Ids
    /\ \A i \in written : obj[i] \in written
    /\ \A m \in Machines : stored[m] \subseteq Rows /\ dead[m] \subseteq Rows

\* No resurrection: a row a machine deleted is never stored there again.
NoResurrection == \A m \in Machines : stored[m] \cap dead[m] = {}

\* Within one object, "pending, never an older row": an object's live entry
\* at m is a causal maximum of the entries of that object m knows.
LiveIsCausalMaxPerObject ==
    \A m \in Machines : \A o \in Named(m) :
        LiveIn(m, o) # NoEntry =>
            \A f \in Known(m) : obj[f] = o => LiveIn(m, o) \notin Anc(f)

\* m's live value is a causal maximum over the entries of the objects it
\* can name.
LiveIsCausalMaxOverNamed ==
    \A m \in Machines : Live(m) # NoEntry => \A f \in KnownN(m) : Live(m) \notin Anc(f)

\* Probe (violated = reachable): a machine's view skips a nameless object's
\* winning entry. Holding its own first write and the other machine's
\* concurrent first entry but not that entry's row, it shows its own value
\* until the row arrives (the narrower rule; calibration
\* SlotNamelessObjectReachable.cfg).
NamelessWinnerNeverSkipped == \A m \in Machines : Live(m) = LiveOf(Known(m))

\* An honest machine never deletes the last row it holds of its live value.
HonestDeletesOnlySuperseded == ~badDel

\* No receiver deletes a current-epoch row on the removed member's tombstone.
RemovedMemberDeletesNoCurrentRow == ~attDel


(* Liveness (under Fairness, once writes stop) *)

\* Convergence: once sync has delivered every message everywhere (Fairness),
\* all machines store the same rows and agree on the live value, which is
\* the global one. Every delivery order is a behaviour of the spec, so the
\* agreement holds whatever order each machine received the messages in.
Convergence ==
    <>[](\A m1, m2 \in Machines :
            /\ stored[m1] = stored[m2]
            /\ Live(m1) = Live(m2)
            /\ Live(m1) = GlobalLive)

\* No loss: every machine ends up holding a row of the global live value.
EveryMachineHoldsLive ==
    <>[](written # {} => \A m \in Machines :
            \E x \in stored[m] : x[1] = GlobalLive /\ Openable(m, x))

\* Every concurrent loser and superseded row is eventually deleted
\* everywhere: only rows of the global live value remain.
LoserEventuallyDeleted ==
    <>[](\A m \in Machines : \A x \in stored[m] : x[1] = GlobalLive)

\* After a removal no machine keeps an old-epoch row.
OldRowsEventuallyGone ==
    <>[](removed => \A m \in Machines : \A x \in stored[m] : x[2] = "new")

\* Executability probe for the calibration table: some behaviour has two
\* concurrent writes, the removal and a rewrite copy (violated = reachable).
NoConcurrentUpdateWithRewrite ==
    ~(/\ \E i, j \in written : i # j /\ i \notin Anc(j) /\ j \notin Anc(i)
      /\ removed
      /\ \E m \in Machines, e \in Ids : <<e, "new">> \in stored[m] /\ <<e, "old">> \in dead[m])
\* Reachability probe: a tombstone that arrived before its row was applied
\* when the row came (violated = reachable).
NoHeldTombstoneApplied ==
    ~\E m \in Machines : \E p \in pend[m] : p.r \in dead[m]
=============================================================================
