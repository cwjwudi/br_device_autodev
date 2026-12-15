(*
 * Official B&R CoTrace CLI Agent - Cyclic State Machine (Phase 5-D)
 *
 * Verified against B&R AS6 CoTrace.fun / CoTrace.typ / CoTrace.var.
 * Host plc-cli cotrace writes gCoTraceAgent.Cfg.* then sets gCoTraceAgent.Cmd.Start := TRUE.
 *
 * State values (gCoTraceAgent.Status.State):
 *   0  = IDLE
 *   10 = RESET_OLD (disable previous ConfigIdent / Recorder for 1 cycle per CoTrace spec)
 *   20 = CREATE_CONFIG
 *   30 = SET_TIMING
 *   35 = SET_OPT_PARAMS (PV task class & PLC sample time)
 *   40 = ADD_DATAPOINTS
 *   45 = ADD_TRIGGER (optional)
 *   50 = RECORDING
 *   60 = SAVE_CSV
 *   70 = DONE
 *   90 = ERROR
 *)

PROGRAM _INIT
	gCoTraceAgent.Cfg.TotalRecordingTime := 1.0;
	gCoTraceAgent.Cfg.TriggerOffsetTime := 0.0;
	gCoTraceAgent.Cfg.PlcSampleTime := 0.0;
	gCoTraceAgent.Cfg.PvTaskClass := 1;
	gCoTraceAgent.Cfg.FileDevice := 'USER';
	gCoTraceAgent.Cfg.FileName := 'cotrace_out';
	gCoTraceAgent.Cfg.ColumnSeparator := ',';
	gCoTraceAgent.Cfg.DecimalMark := '.';
	gCoTraceAgent.Status.State := 0;
END_PROGRAM

PROGRAM _CYCLIC
	IF gCoTraceAgent.Cmd.Reset THEN
		gCoTraceAgent.Cmd.Reset := FALSE;
		gCoTraceAgent.Cmd.Start := FALSE;
		gCoTraceAgent.Cmd.ForceTrigger := FALSE;
		gCoTraceAgent.Cmd.ForceStop := FALSE;
		fbCreate.Enable := FALSE;
		fbSetTiming.Execute := FALSE;
		fbOptParam.Execute := FALSE;
		fbAddDp.Execute := FALSE;
		fbAddTrig.Execute := FALSE;
		fbRecorder.Enable := FALSE;
		fbRecorder.ForceStartTrigger := FALSE;
		fbRecorder.ForceStop := FALSE;
		fbSaveCsv.Execute := FALSE;
		gCoTraceAgent.Status.Busy := FALSE;
		gCoTraceAgent.Status.Done := FALSE;
		gCoTraceAgent.Status.DataAvailable := FALSE;
		gCoTraceAgent.Status.Saved := FALSE;
		gCoTraceAgent.Status.Error := FALSE;
		gCoTraceAgent.Status.ErrorStep := 0;
		gCoTraceAgent.Status.StatusID := 0;
		gCoTraceAgent.Status.State := 0;
	END_IF;

	CASE gCoTraceAgent.Status.State OF
		0, 70, 90: (* IDLE / DONE / ERROR *)
			IF gCoTraceAgent.Cmd.Start THEN
				gCoTraceAgent.Cmd.Start := FALSE;
				gCoTraceAgent.Status.Busy := TRUE;
				gCoTraceAgent.Status.Done := FALSE;
				gCoTraceAgent.Status.DataAvailable := FALSE;
				gCoTraceAgent.Status.Saved := FALSE;
				gCoTraceAgent.Status.Error := FALSE;
				gCoTraceAgent.Status.ErrorStep := 0;
				gCoTraceAgent.Status.StatusID := 0;
				gCoTraceAgent.Status.OutputFileName := '';
				gCoTraceAgent.Status.RunCounter := gCoTraceAgent.Status.RunCounter + 1;

				(* CoTrace spec: disable old Recorder & ConfigCreate before creating a new ConfigIdent *)
				fbSaveCsv.Execute := FALSE;
				fbRecorder.Enable := FALSE;
				fbRecorder.ForceStartTrigger := FALSE;
				fbRecorder.ForceStop := FALSE;
				fbCreate.Enable := FALSE;
				fbSetTiming.Execute := FALSE;
				fbOptParam.Execute := FALSE;
				fbAddDp.Execute := FALSE;
				fbAddTrig.Execute := FALSE;
				waitCycles := 0;
				gCoTraceAgent.Status.State := 10;
			END_IF;

		10: (* RESET_OLD: wait 2 cycles so old ConfigIdent/DataIdent are fully released *)
			waitCycles := waitCycles + 1;
			IF (NOT fbRecorder.Active) AND (NOT fbCreate.Active) AND (waitCycles >= 2) THEN
				fbCreate.Enable := TRUE;
				gCoTraceAgent.Status.State := 20;
			END_IF;

		20: (* CREATE_CONFIG *)
			IF fbCreate.Error THEN
				gCoTraceAgent.Status.Error := TRUE;
				gCoTraceAgent.Status.ErrorStep := 20;
				gCoTraceAgent.Status.StatusID := fbCreate.StatusID;
				gCoTraceAgent.Status.Busy := FALSE;
				gCoTraceAgent.Status.State := 90;
			ELSIF fbCreate.Active THEN
				fbSetTiming.ConfigIdent := fbCreate.ConfigIdent;
				fbSetTiming.TotalRecordingTime := gCoTraceAgent.Cfg.TotalRecordingTime;
				fbSetTiming.TriggerOffsetTime := gCoTraceAgent.Cfg.TriggerOffsetTime;
				fbSetTiming.Execute := TRUE;
				gCoTraceAgent.Status.State := 30;
			END_IF;

		30: (* SET_TIMING *)
			IF fbSetTiming.Error THEN
				gCoTraceAgent.Status.Error := TRUE;
				gCoTraceAgent.Status.ErrorStep := 30;
				gCoTraceAgent.Status.StatusID := fbSetTiming.StatusID;
				gCoTraceAgent.Status.Busy := FALSE;
				fbSetTiming.Execute := FALSE;
				gCoTraceAgent.Status.State := 90;
			ELSIF fbSetTiming.Done THEN
				fbSetTiming.Execute := FALSE;
				optPhase := 0;
				gCoTraceAgent.Status.State := 35;
			END_IF;

		35: (* SET_OPT_PARAMS: PvTaskClass (phase 0) and PlcSampleTime (phase 1) *)
			IF optPhase = 0 THEN
				IF gCoTraceAgent.Cfg.PvTaskClass >= 1 AND gCoTraceAgent.Cfg.PvTaskClass <= 8 THEN
					IF NOT fbOptParam.Execute THEN
						fbOptParam.ConfigIdent := fbCreate.ConfigIdent;
						fbOptParam.Parameter := coTRACE_PARAM_PV_TASK_CLASS;
						fbOptParam.Value := USINT_TO_REAL(gCoTraceAgent.Cfg.PvTaskClass);
						fbOptParam.Execute := TRUE;
					ELSIF fbOptParam.Error THEN
						gCoTraceAgent.Status.Error := TRUE;
						gCoTraceAgent.Status.ErrorStep := 35;
						gCoTraceAgent.Status.StatusID := fbOptParam.StatusID;
						gCoTraceAgent.Status.Busy := FALSE;
						fbOptParam.Execute := FALSE;
						gCoTraceAgent.Status.State := 90;
					ELSIF fbOptParam.Done THEN
						fbOptParam.Execute := FALSE;
						optPhase := 1;
					END_IF;
				ELSE
					optPhase := 1;
				END_IF;
			ELSIF optPhase = 1 THEN
				IF gCoTraceAgent.Cfg.PlcSampleTime > 0.0 THEN
					IF NOT fbOptParam.Execute THEN
						fbOptParam.ConfigIdent := fbCreate.ConfigIdent;
						fbOptParam.Parameter := coTRACE_PARAM_PLC_SAMPLE_TIME;
						fbOptParam.Value := gCoTraceAgent.Cfg.PlcSampleTime;
						fbOptParam.Execute := TRUE;
					ELSIF fbOptParam.Error THEN
						gCoTraceAgent.Status.Error := TRUE;
						gCoTraceAgent.Status.ErrorStep := 36;
						gCoTraceAgent.Status.StatusID := fbOptParam.StatusID;
						gCoTraceAgent.Status.Busy := FALSE;
						fbOptParam.Execute := FALSE;
						gCoTraceAgent.Status.State := 90;
					ELSIF fbOptParam.Done THEN
						fbOptParam.Execute := FALSE;
						dpIdx := 0;
						gCoTraceAgent.Status.State := 40;
					END_IF;
				ELSE
					dpIdx := 0;
					gCoTraceAgent.Status.State := 40;
				END_IF;
			END_IF;

		40: (* ADD_DATAPOINTS *)
			IF (gCoTraceAgent.Cfg.DataPointCount = 0) OR (dpIdx >= gCoTraceAgent.Cfg.DataPointCount) OR (dpIdx > 15) THEN
				IF gCoTraceAgent.Cfg.TriggerEnabled THEN
					gCoTraceAgent.Status.State := 45;
				ELSE
					fbRecorder.ConfigIdent := fbCreate.ConfigIdent;
					fbRecorder.ForceStartTrigger := FALSE;
					fbRecorder.ForceStop := FALSE;
					fbRecorder.Enable := TRUE;
					gCoTraceAgent.Status.State := 50;
				END_IF;
			ELSE
				IF NOT fbAddDp.Execute THEN
					fbAddDp.ConfigIdent := fbCreate.ConfigIdent;
					fbAddDp.DataPointName := gCoTraceAgent.Cfg.DataPoints[dpIdx];
					fbAddDp.Execute := TRUE;
				ELSIF fbAddDp.Error THEN
					gCoTraceAgent.Status.Error := TRUE;
					gCoTraceAgent.Status.ErrorStep := 40;
					gCoTraceAgent.Status.StatusID := fbAddDp.StatusID;
					gCoTraceAgent.Status.Busy := FALSE;
					fbAddDp.Execute := FALSE;
					gCoTraceAgent.Status.State := 90;
				ELSIF fbAddDp.Done THEN
					fbAddDp.Execute := FALSE;
					dpIdx := dpIdx + 1;
				END_IF;
			END_IF;

		45: (* ADD_TRIGGER *)
			IF NOT fbAddTrig.Execute THEN
				fbAddTrig.ConfigIdent := fbCreate.ConfigIdent;
				fbAddTrig.DataPointName := gCoTraceAgent.Cfg.TriggerDataPoint;
				fbAddTrig.Condition := gCoTraceAgent.Cfg.TriggerCondition;
				fbAddTrig.Threshold := gCoTraceAgent.Cfg.TriggerThreshold;
				fbAddTrig.Window := gCoTraceAgent.Cfg.TriggerWindow;
				fbAddTrig.Execute := TRUE;
			ELSIF fbAddTrig.Error THEN
				gCoTraceAgent.Status.Error := TRUE;
				gCoTraceAgent.Status.ErrorStep := 45;
				gCoTraceAgent.Status.StatusID := fbAddTrig.StatusID;
				gCoTraceAgent.Status.Busy := FALSE;
				fbAddTrig.Execute := FALSE;
				gCoTraceAgent.Status.State := 90;
			ELSIF fbAddTrig.Done THEN
				fbAddTrig.Execute := FALSE;
				fbRecorder.ConfigIdent := fbCreate.ConfigIdent;
				fbRecorder.ForceStartTrigger := FALSE;
				fbRecorder.ForceStop := FALSE;
				fbRecorder.Enable := TRUE;
				gCoTraceAgent.Status.State := 50;
			END_IF;

		50: (* RECORDING *)
			IF (NOT gCoTraceAgent.Cfg.TriggerEnabled) AND fbRecorder.WaitsOnStartTrigger THEN
				fbRecorder.ForceStartTrigger := TRUE;
			ELSIF gCoTraceAgent.Cmd.ForceTrigger AND fbRecorder.WaitsOnStartTrigger THEN
				fbRecorder.ForceStartTrigger := TRUE;
				gCoTraceAgent.Cmd.ForceTrigger := FALSE;
			END_IF;
			IF gCoTraceAgent.Cmd.ForceStop AND fbRecorder.WaitsOnStopEvent THEN
				fbRecorder.ForceStop := TRUE;
				gCoTraceAgent.Cmd.ForceStop := FALSE;
			END_IF;

			IF fbRecorder.Error THEN
				gCoTraceAgent.Status.Error := TRUE;
				gCoTraceAgent.Status.ErrorStep := 50;
				gCoTraceAgent.Status.StatusID := fbRecorder.StatusID;
				gCoTraceAgent.Status.Busy := FALSE;
				gCoTraceAgent.Status.State := 90;
			ELSIF fbRecorder.DataAvailable THEN
				gCoTraceAgent.Status.DataAvailable := TRUE;
				fbSaveCsv.DataIdent := fbRecorder.DataIdent;
				fbSaveCsv.FileDevice := gCoTraceAgent.Cfg.FileDevice;
				fbSaveCsv.FileName := gCoTraceAgent.Cfg.FileName;
				IF gCoTraceAgent.Cfg.ColumnSeparator = '' THEN
					fbSaveCsv.ColumnSeparator := ',';
				ELSE
					fbSaveCsv.ColumnSeparator := gCoTraceAgent.Cfg.ColumnSeparator;
				END_IF;
				IF gCoTraceAgent.Cfg.DecimalMark = '' THEN
					fbSaveCsv.DecimalMark := '.';
				ELSE
					fbSaveCsv.DecimalMark := gCoTraceAgent.Cfg.DecimalMark;
				END_IF;
				fbSaveCsv.Execute := TRUE;
				gCoTraceAgent.Status.State := 60;
			END_IF;

		60: (* SAVE_CSV *)
			IF fbSaveCsv.Error THEN
				gCoTraceAgent.Status.Error := TRUE;
				gCoTraceAgent.Status.ErrorStep := 60;
				gCoTraceAgent.Status.StatusID := fbSaveCsv.StatusID;
				gCoTraceAgent.Status.Busy := FALSE;
				fbSaveCsv.Execute := FALSE;
				gCoTraceAgent.Status.State := 90;
			ELSIF fbSaveCsv.Done THEN
				fbSaveCsv.Execute := FALSE;
				gCoTraceAgent.Status.Saved := TRUE;
				gCoTraceAgent.Status.Done := TRUE;
				gCoTraceAgent.Status.Busy := FALSE;
				gCoTraceAgent.Status.OutputFileName := CONCAT(gCoTraceAgent.Cfg.FileName, '_001.csv');
				gCoTraceAgent.Status.State := 70;
			END_IF;
	END_CASE;

	fbCreate();
	fbSetTiming();
	fbOptParam();
	fbAddDp();
	fbAddTrig();
	fbRecorder();
	fbSaveCsv();

	gCoTraceAgent.Status.RecorderState := fbRecorder.TraceStatus;
END_PROGRAM
