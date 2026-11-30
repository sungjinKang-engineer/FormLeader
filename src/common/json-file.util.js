'use strict';
/** 공통: JSON 파일 동기 읽기 (UTF-8). 형식이 잘못되면 JSON.parse 오류를 그대로 던진다 */
const fs = require('fs');

function readJsonFileSync(file) {
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

module.exports = { readJsonFileSync };
