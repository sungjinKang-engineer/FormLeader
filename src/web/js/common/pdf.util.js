'use strict';
/** 웹 공통: pdf.js 불러오기와 문서 열기 (검수 원본·서식 샘플·문서 비교에서 함께 사용) */
window.FR = window.FR || {};

(() => {
  const BASE = '/vendor/pdfjs';
  let library = null;

  function load() {
    if (!library) {
      library = import(`${BASE}/build/pdf.min.mjs`).then((m) => {
        m.GlobalWorkerOptions.workerSrc = `${BASE}/build/pdf.worker.min.mjs`;
        return m;
      });
      library.catch(() => { library = null; }); // 실패하면 다음에 다시 시도
    }
    return library;
  }

  /** @returns {Promise<{loadingTask:object, getPage:Function}>} pdf.js 문서 객체 */
  FR.openPdf = async (url) => {
    const pdfjs = await load();
    return pdfjs.getDocument({
      url,
      cMapUrl: `${BASE}/cmaps/`,
      cMapPacked: true, // 한글 등 CJK 비임베디드 글꼴용
      standardFontDataUrl: `${BASE}/standard_fonts/`,
      wasmUrl: `${BASE}/wasm/`,
      iccUrl: `${BASE}/iccs/`, // 스캔 PDF 의 색상 정보
    }).promise;
  };
})();
