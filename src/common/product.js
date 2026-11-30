"use strict";
/**
 * 공통: 외부와 주고받을 때 쓰는 제품 식별명 (API 헤더, 엔진 작업명, FTP, 내보내기 파일 등)
 * OCR 엔진(TextSense AI OCR)이 정한 경로·요청 형식과 TEXTSENSE_* 설정 이름은 여기 해당하지 않는다.
 */
const { version } = require("../../package.json");

const PRODUCT_NAME = "DocSquare";
/** 브라우저가 보내는 X-Requested-With 값 (웹: branding.util.js 의 FR.REQUEST_HEADERS 와 같아야 한다) */
const REQUEST_MARK = PRODUCT_NAME;
/** 엔진·업무 서버로 보내는 요청의 User-Agent */
const USER_AGENT = `${PRODUCT_NAME}/${version}`;

module.exports = { PRODUCT_NAME, REQUEST_MARK, USER_AGENT };
