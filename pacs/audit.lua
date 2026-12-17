-- Report every study the PACS receives to the audit log.
-- Fires once a study has had no new images for StableAge seconds.
function OnStableStudy(studyId, tags, metadata)
  -- skip the temporary copies made by scripts/deidentify.py; that script audits itself
  if metadata and metadata['AnonymizedFrom'] then
    return
  end
  local event = {
    actor = 'pacs',
    action = 'study_received',
    subject = tags['AccessionNumber'] or '',
    detail = { orthanc_id = studyId, study_uid = tags['StudyInstanceUID'] or '' }
  }
  HttpPost('http://orders:8000/audit', DumpJson(event, true), { ['Content-Type'] = 'application/json' })
end
