import json
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from config import LEARNING
from learning.store import LearningStore
from learning.labs.lifecycle import annotate_report, lifecycle_status, record_decision


@pytest.fixture
def store(tmp_path):
    return LearningStore(str(tmp_path/'test.db'))


def test_default_annotation_preserves_verdict_and_does_not_write(store):
    report = {'status':'candidate_rejected','holdout_opened':True}
    value = annotate_report(store,'entry_policy','study',report)
    assert value['status'] == report['status']
    assert value['lifecycle']['status'] == 'active'
    assert value['lifecycle']['updated_at_ms'] is None
    assert 'lifecycle' not in report
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learning_metadata WHERE key LIKE 'lab_lifecycle:%'").fetchone()[0] == 0


def test_review_records_are_scoped_and_cannot_reactivate(store):
    decision = record_decision(store,'entry_policy','study','rejected', reason='reviewed',
                               evidence_refs=['r1','r2','r3'],expected_revision=0,now_ms=1)
    assert decision['status'] == 'rejected'
    assert lifecycle_status(store,'exit_policy','study')['status'] == 'active'
    with pytest.raises(ValueError,match='revision changed'):
        record_decision(store,'entry_policy','study','retired',reason='done',evidence_refs=['r4'],expected_revision=0)
    with pytest.raises(ValueError,match='reactivate'):
        record_decision(store,'entry_policy','study','active',reason='reset',evidence_refs=['r4'],expected_revision=1)
    record_decision(store,'entry_policy','study','retired',reason='done',evidence_refs=['r4'],expected_revision=1)
    with store._connect() as conn:
        rows=conn.execute("SELECT value FROM learning_metadata WHERE key LIKE '%:event:%' ORDER BY key").fetchall()
    assert len(rows)==2
    assert json.loads(rows[-1][0])['before']==decision


@pytest.mark.parametrize('refs',[[],['r1'],['r1','r1','r2'],['r1','r2','']])
def test_rejection_requires_distinct_review_references(store,refs):
    with pytest.raises(ValueError):
        record_decision(store,'entry_policy','study','rejected',reason='review',evidence_refs=refs,expected_revision=0)
    assert lifecycle_status(store,'entry_policy','study')['revision']==0


def test_concurrent_decisions_have_one_winner(store):
    def write(i):
        try:
            return record_decision(store,'execution','study','retired',reason=str(i),evidence_refs=[str(i)],expected_revision=0)
        except ValueError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(write,range(2)))
    assert sum(r is not None for r in results)==1
    assert lifecycle_status(store,'execution','study')['revision']==1


def test_receipt_failure_rolls_back_state(store):
    with store._connect() as conn:
        conn.execute("""CREATE TRIGGER fail_receipt BEFORE INSERT ON learning_metadata
          WHEN NEW.key LIKE '%:event:%' BEGIN SELECT RAISE(ABORT,'receipt failed'); END""")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError,match='receipt failed'):
        record_decision(store,'execution','study','retired',reason='done',evidence_refs=['review'],expected_revision=0)
    assert lifecycle_status(store,'execution','study')['revision']==0


def test_all_six_real_report_paths_receive_lifecycle(store):
    from learning.labs.entry_policy import EntryPolicyLab,load_latest_entry_policy_lab
    from learning.labs.exit_policy import ExitPolicyLab
    from learning.labs.execution import ExecutionLab
    from learning.evaluation.regime import RegimeAwareEvaluator
    from learning.labs.session_breakout import SessionBreakoutLab
    from market.macro_correlation import MacroCorrelation
    reports=[EntryPolicyLab(store).run(),ExitPolicyLab(store).run(),ExecutionLab(store).run(),
             RegimeAwareEvaluator(store).run(backfill=False),SessionBreakoutLab(store).run(),MacroCorrelation(store).run()]
    assert {r['lifecycle']['lab'] for r in reports}=={'entry_policy','exit_policy','execution','regime_evaluation','session_breakout','macro_correlation'}
    assert all(r['lifecycle']['status']=='active' for r in reports)
    # Legacy cache read adds current lifecycle without rewriting original report.
    key='entry_policy_lab_latest:'+LEARNING.strategy_version
    raw=json.dumps({'status':'insufficient_data','generated_at_ms':1})
    store.set_metadata(key,raw)
    record_decision(store,'entry_policy',LEARNING.strategy_version,'retired',reason='review',evidence_refs=['ref'],expected_revision=0)
    result=load_latest_entry_policy_lab(store,LEARNING.strategy_version)
    assert result['status']=='insufficient_data' and result['lifecycle']['status']=='retired'
    assert store.get_metadata(key)==raw


def test_cli_reads_and_records_without_running_lab(tmp_path):
    root=Path(__file__).resolve().parents[1]
    env=dict(os.environ,LEARNING_DB_PATH=str(tmp_path/'cli.db'),PYTHONUTF8='1',NTFY_ENABLED='false')
    cmd=[sys.executable,str(root/'learning_cli.py'),'lab-lifecycle','--lab','execution','--scope','study']
    result=subprocess.run(cmd,cwd=tmp_path,env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['revision']==0
    result=subprocess.run(cmd+['--set-status','retired','--reason','review','--evidence-ref','review-id','--expected-revision','0'],
        cwd=tmp_path,env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['status']=='retired'


def test_state_failure_rolls_back_the_preceding_receipt(store):
    with store._connect() as conn:
        conn.execute("""CREATE TRIGGER fail_state BEFORE INSERT ON learning_metadata
          WHEN NEW.key NOT LIKE '%:event:%' BEGIN SELECT RAISE(ABORT,'state failed'); END""")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError,match='state failed'):
        record_decision(store,'execution','study','retired',reason='done',evidence_refs=['review'],expected_revision=0)
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learning_metadata WHERE key LIKE 'lab_lifecycle:%'").fetchone()[0]==0


def test_corrupt_record_never_silently_reactivates(store):
    from learning.labs.lifecycle import _key
    store.set_metadata(_key('execution','study'),'{"status":"retired","revision":-1}')
    with pytest.raises(ValueError,match='Invalid lab lifecycle'):
        lifecycle_status(store,'execution','study')
