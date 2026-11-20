---- MODULE OrgAdmissionReaders ----
(***************************************************************************)
(* A member that is not a reader (bead auto-yhsbs.8): two joiners, j2      *)
(* holding only a non-content-granting role (a host service), generation   *)
(* grants provisioned to readers and delivered on a pull, under the final  *)
(* rules (auto-qrmlg.12) with removals.                                    *)
(***************************************************************************)
EXTENDS OrgAdmission

MCJoiners == {"j1", "j2"}
MCNonReaders == {"j2"}
MCTrue == TRUE
====
