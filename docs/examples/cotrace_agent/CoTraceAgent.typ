(*
 * Official B&R CoTrace CLI Agent - Type Declarations (Phase 5-D)
 * Verified against AS6 CoTrace.fun / CoTrace.typ / CoTrace.var
 *)

TYPE
	CoTraceAgentCmd_typ : STRUCT
		Start : BOOL;
		ForceTrigger : BOOL;
		ForceStop : BOOL;
		Reset : BOOL;
	END_STRUCT;

	CoTraceAgentCfg_typ : STRUCT
		TotalRecordingTime : REAL;
		TriggerOffsetTime : REAL;
		PlcSampleTime : REAL;
		PvTaskClass : USINT;
		DataPointCount : USINT;
		DataPoints : ARRAY[0..15] OF STRING[127];
		TriggerEnabled : BOOL;
		TriggerDataPoint : STRING[127];
		TriggerCondition : DINT;
		TriggerThreshold : LREAL;
		TriggerWindow : LREAL;
		FileDevice : STRING[63];
		FileName : STRING[63];
		ColumnSeparator : STRING[1];
		DecimalMark : STRING[1];
	END_STRUCT;

	CoTraceAgentStatus_typ : STRUCT
		State : UINT;
		Busy : BOOL;
		Done : BOOL;
		DataAvailable : BOOL;
		Saved : BOOL;
		Error : BOOL;
		ErrorStep : UINT;
		StatusID : DINT;
		RecorderState : DINT;
		OutputFileName : STRING[80];
		RunCounter : UDINT;
	END_STRUCT;

	CoTraceAgent_typ : STRUCT
		Cmd : CoTraceAgentCmd_typ;
		Cfg : CoTraceAgentCfg_typ;
		Status : CoTraceAgentStatus_typ;
	END_STRUCT;
END_TYPE
