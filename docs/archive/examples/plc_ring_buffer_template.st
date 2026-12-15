(*
 * Phase 5-C Standard PLC-Side High-Frequency Ring Buffer Template (IEC 61131-3 ST)
 *
 * Place in a deterministic hard-real-time Task Class (e.g. TC#1 = 1 ms or 400 us).
 * The host PC polls via br_plc_toolchain.RingBufferCollector every 50-100 ms using
 * a single PVI block read (~15 ms), retrieving 50-256 deterministic samples per round
 * (< 0.1 ms effective host communication cost per frame).
 *)

(* --- Types.typ ---
TYPE
    TraceRingBuffer_typ : STRUCT
        SeqNo          : UDINT;                  (* Monotonic sample counter; increments AFTER writing slot *)
        WriteIdx       : UINT;                   (* Latest written slot index: 0 .. CAPACITY-1 *)
        Capacity       : UINT;                   (* Constant buffer depth, e.g. 256 *)
        SamplePeriodUs : UDINT;                  (* Task cycle time in microseconds, e.g. 1000 *)
        TimestampsUs   : ARRAY[0..255] OF UDINT; (* Microsecond monotonic timestamp per sample *)
        Ch0            : ARRAY[0..255] OF REAL;  (* Channel 0: e.g. Axis actual position *)
        Ch1            : ARRAY[0..255] OF REAL;  (* Channel 1: e.g. Axis actual velocity *)
        Ch2            : ARRAY[0..255] OF REAL;  (* Channel 2: e.g. Torque / current *)
        Ch3            : ARRAY[0..255] OF DINT;  (* Channel 3: e.g. State machine enum *)
    END_STRUCT;
END_TYPE
*)

(* --- Init.st --- *)
PROGRAM _INIT
    gTraceRing.SeqNo          := 0;
    gTraceRing.WriteIdx       := 0;
    gTraceRing.Capacity       := 256;
    gTraceRing.SamplePeriodUs := 1000; (* 1 ms = 1000 Hz *)
END_PROGRAM

(* --- Cyclic.st (assigned to Task Class #1, e.g. 1 ms) --- *)
PROGRAM _CYCLIC
    VAR
        slot : UINT;
    END_VAR

    slot := UDINT_TO_UINT(gTraceRing.SeqNo MOD UDINT_TO_UDINT(gTraceRing.Capacity));

    (* Write all channel arrays BEFORE advancing SeqNo so host torn-read guard works *)
    gTraceRing.TimestampsUs[slot] := gTraceRing.SeqNo * gTraceRing.SamplePeriodUs;
    gTraceRing.Ch0[slot]          := gAxisActPosition;
    gTraceRing.Ch1[slot]          := gAxisActVelocity;
    gTraceRing.Ch2[slot]          := gAxisActTorque;
    gTraceRing.Ch3[slot]          := gMachineState;

    gTraceRing.WriteIdx := slot;
    gTraceRing.SeqNo    := gTraceRing.SeqNo + 1;
END_PROGRAM
