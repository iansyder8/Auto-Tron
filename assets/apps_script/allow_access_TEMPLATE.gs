/**
 * <EVENT> — grant IMPORTRANGE "Allow access" for all three sources, no clicking.
 *
 * Paste into the SAME Apps Script project as eytc26_repoint.gs (or its own) and
 * run allowAccess<EVENT>(). Accept the authorisation prompt on first run.
 * Expect "HTTP 200" logged for each source; then reload the AI Input sheet and
 * the referee list / games / fitness should populate within a few seconds.
 *
 * (Uses the documented-in-the-wild externaldata/addimportrangepermissions
 * endpoint — the same grant the Allow access button performs.)
 */

var HOST_ID = '<AI INPUT SHEET ID>'; // AI Input <EVENT>

var DONORS = {
  'Tournament_information_<EVENT>':        '<TOURNAMENT INFORMATION SHEET ID>',
  'Cooper Test - <EVENT> (Responses)':    '<COOPER RESPONSES SHEET ID>',
  'Coaching appointments_<EVENT>':         '<COACHING APPOINTMENTS SHEET ID>'
};

function allowAccess<EVENT>() {
  var token = ScriptApp.getOAuthToken();
  Object.keys(DONORS).forEach(function (name) {
    var url = 'https://docs.google.com/spreadsheets/d/' + HOST_ID +
              '/externaldata/addimportrangepermissions?donorDocId=' + DONORS[name];
    var resp = UrlFetchApp.fetch(url, {
      method: 'post',
      headers: { Authorization: 'Bearer ' + token },
      muteHttpExceptions: true
    });
    Logger.log(name + ' -> HTTP ' + resp.getResponseCode());
  });
  // touch the sheet so formulas recalc promptly
  SpreadsheetApp.openById(HOST_ID).getSheetByName('SOURCE - UPDATE')
    .getRange('A2').setValue('Sources connected ' + new Date().toISOString());
  Logger.log('Done — reload the AI Input sheet and check the Referee tab.');
}
