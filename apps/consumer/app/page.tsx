"use client";

import { useState } from "react";

export default function PatientPortal() {
  const [reportText, setReportText] = useState("");
  const [explanation, setExplanation] = useState<any>(null);
  const [readingLevel, setReadingLevel] = useState("intermediate");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const handleExplain = async () => {
    if (!reportText.trim()) {
      setError("Please paste your radiology report first");
      return;
    }

    setLoading(true);
    setError("");
    setExplanation(null);

    try {
      // Routed through this app's own server so the API key stays server-side.
      const response = await fetch("/api/explain", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          report_text: reportText,
          reading_level: readingLevel,
        }),
      });

      if (response.ok) {
        const data = await response.json();
        setExplanation(data);
      } else if (response.status === 429) {
        // The proxy writes this one: it distinguishes "busy, retry later"
        // from "broken", which matters to someone waiting on their results.
        const data = await response.json().catch(() => null);
        setError(
          data?.detail ??
            "The explanation service is busy right now. Please try again in a little while."
        );
      } else {
        setError("Unable to generate an explanation right now. Please try again later.");
      }
    } catch (err) {
      setError("Could not connect to the API. Please try again later.");
      console.error(err);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-gradient-to-br from-blue-50 via-white to-indigo-50">
      {/* Header */}
      <header className="bg-white shadow-sm border-b border-gray-200">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6">
          <div className="flex items-center space-x-3">
            <div className="w-14 h-14 bg-indigo-600 rounded-xl flex items-center justify-center shadow-lg">
              <svg className="w-8 h-8 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
            </div>
            <div>
              <h1 className="text-3xl font-bold text-gray-900">LuminaMed Patient Portal</h1>
              <p className="text-sm text-gray-600">Understanding your radiology report, simplified</p>
            </div>
          </div>
        </div>
      </header>

      {/*
        These were trust badges: "HIPAA Compliant" in green with a tick, and
        "Secure & Private" in blue with a padlock.

        Neither was true. The README and ARCHITECTURE both state plainly that
        no compliance assessment has been done and that the system is not
        HIPAA-, PIPEDA- or PHIPA-assessed -- so the badge contradicted the
        project's own documentation on the one page patients actually read.
        "Secure & Private" promised a patient their report stayed private
        while it was being sent to a third-party model API.

        What replaces them is what the code actually does. A green tick is a
        promise, so nothing here wears one.
      */}
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-4">
        <div className="flex flex-wrap gap-3 justify-center text-sm">
          <span className="inline-flex items-center px-4 py-1.5 bg-amber-50 text-amber-800 rounded-full font-medium border border-amber-200">
            <svg className="w-4 h-4 mr-1.5" fill="currentColor" viewBox="0 0 20 20">
              <path fillRule="evenodd" d="M8.257 3.099c.765-1.36 2.722-1.36 3.486 0l5.58 9.92c.75 1.334-.213 2.98-1.742 2.98H4.42c-1.53 0-2.493-1.646-1.743-2.98l5.58-9.92zM11 13a1 1 0 11-2 0 1 1 0 012 0zm-1-8a1 1 0 00-1 1v3a1 1 0 002 0V6a1 1 0 00-1-1z" clipRule="evenodd" />
            </svg>
            Research use only
          </span>
          <span className="inline-flex items-center px-4 py-1.5 bg-gray-50 text-gray-700 rounded-full font-medium border border-gray-200">
            <svg className="w-4 h-4 mr-1.5" fill="currentColor" viewBox="0 0 20 20">
              <path fillRule="evenodd" d="M4.083 9h1.946c.089-1.546.383-2.97.837-4.118A6.004 6.004 0 004.083 9zM10 2a8 8 0 100 16 8 8 0 000-16zm0 2c-.076 0-.232.032-.465.262-.238.234-.497.623-.737 1.182-.389.907-.673 2.142-.766 3.556h3.936c-.093-1.414-.377-2.649-.766-3.556-.24-.56-.5-.948-.737-1.182C10.232 4.032 10.076 4 10 4zm3.971 5c-.089-1.546-.383-2.97-.837-4.118A6.004 6.004 0 0115.917 9h-1.946zm-2.003 2H8.032c.093 1.414.377 2.649.766 3.556.24.56.5.948.737 1.182.233.23.389.262.465.262.076 0 .232-.032.465-.262.238-.234.498-.623.737-1.182.389-.907.673-2.142.766-3.556zm1.166 4.118c.454-1.147.748-2.572.837-4.118h1.946a6.004 6.004 0 01-2.783 4.118zm-6.268 0C6.412 13.97 6.118 12.546 6.03 11H4.083a6.004 6.004 0 002.783 4.118z" clipRule="evenodd" />
            </svg>
            Sent to an external AI service
          </span>
          <span className="inline-flex items-center px-4 py-1.5 bg-gray-50 text-gray-700 rounded-full font-medium border border-gray-200">
            <svg className="w-4 h-4 mr-1.5" fill="currentColor" viewBox="0 0 20 20">
              <path fillRule="evenodd" d="M3 17a1 1 0 011-1h12a1 1 0 110 2H4a1 1 0 01-1-1zM6.293 6.707a1 1 0 010-1.414l3-3a1 1 0 011.414 0l3 3a1 1 0 01-1.414 1.414L11 5.414V13a1 1 0 11-2 0V5.414L7.707 6.707a1 1 0 01-1.414 0z" clipRule="evenodd" />
            </svg>
            Not saved by this tool
          </span>
          <span className="inline-flex items-center px-4 py-1.5 bg-purple-50 text-purple-700 rounded-full font-medium border border-purple-200">
            <svg className="w-4 h-4 mr-1.5" fill="currentColor" viewBox="0 0 20 20">
              <path d="M13 7H7v6h6V7z" />
              <path fillRule="evenodd" d="M7 2a1 1 0 012 0v1h2V2a1 1 0 112 0v1h2a2 2 0 012 2v2h1a1 1 0 110 2h-1v2h1a1 1 0 110 2h-1v2a2 2 0 01-2 2h-2v1a1 1 0 11-2 0v-1H9v1a1 1 0 11-2 0v-1H5a2 2 0 01-2-2v-2H2a1 1 0 110-2h1V9H2a1 1 0 010-2h1V5a2 2 0 012-2h2V2zM5 5h10v10H5V5z" clipRule="evenodd" />
            </svg>
            AI-Powered
          </span>
        </div>
      </div>

      {/* Main Content */}
      <main className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
          
          {/* Left Panel - Input */}
          <div className="bg-white rounded-2xl shadow-lg p-8 border border-gray-100">
            <h2 className="text-2xl font-bold text-gray-900 mb-2">
              Your Radiology Report
            </h2>
            <p className="text-sm text-gray-600 mb-6">
              Paste your radiology report below to receive a clear explanation.
            </p>

            <label className="block text-sm font-semibold text-gray-700 mb-2">
              Report Text
            </label>
            <textarea
              className="w-full h-64 px-4 py-3 border-2 border-gray-200 rounded-xl focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 resize-none font-mono text-sm text-gray-900 bg-white transition-all"
              placeholder="IMPRESSION:&#10;&#10;Example: The diagnostic quality of this chest X-ray is severely limited by technical errors, rendering the study non-diagnostic and necessitating repeat imaging despite the lack of definitively identified acute pathology..."
              value={reportText}
              onChange={(e) => setReportText(e.target.value)}
            />

            <div className="mt-6">
              <label className="block text-sm font-semibold text-gray-700 mb-2">
                Reading Level
              </label>
              <select
                className="w-full px-4 py-3 border-2 border-gray-200 rounded-xl focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 text-gray-900 bg-white transition-all"
                value={readingLevel}
                onChange={(e) => setReadingLevel(e.target.value)}
              >
                <option value="basic">Basic (5th-6th Grade)</option>
                <option value="intermediate">Intermediate (8th Grade)</option>
                <option value="advanced">Advanced (12th Grade)</option>
              </select>
            </div>

            {error && (
              <div className="mt-4 p-4 bg-red-50 border border-red-200 rounded-xl">
                <p className="text-sm text-red-700">{error}</p>
              </div>
            )}

            <button
              onClick={handleExplain}
              disabled={loading || !reportText.trim()}
              className="mt-6 w-full bg-indigo-600 hover:bg-indigo-700 disabled:bg-gray-300 disabled:cursor-not-allowed text-white font-semibold py-4 px-6 rounded-xl transition-all duration-200 flex items-center justify-center space-x-2 shadow-lg hover:shadow-xl transform hover:-translate-y-0.5"
            >
              {loading ? (
                <>
                  <svg className="animate-spin h-5 w-5 text-white" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
                    <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
                    <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                  </svg>
                  <span>Analyzing your report...</span>
                </>
              ) : (
                <>
                  <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 10V3L4 14h7v7l9-11h-7z" />
                  </svg>
                  <span>Explain My Report</span>
                </>
              )}
            </button>
          </div>

          {/* Right Panel - Output */}
          <div className="bg-white rounded-2xl shadow-lg p-8 border border-gray-100">
            <h2 className="text-2xl font-bold text-gray-900 mb-6">
              Plain Language Explanation
            </h2>

            {!explanation && !loading && (
              <div className="h-full flex items-center justify-center py-20">
                <div className="text-center text-gray-400">
                  <svg className="mx-auto h-20 w-20 mb-4 opacity-50" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
                  </svg>
                  <p className="text-lg font-medium">Your explanation will appear here</p>
                  <p className="text-sm mt-2">Paste your report and click "Explain My Report"</p>
                </div>
              </div>
            )}

            {loading && (
              <div className="h-full flex items-center justify-center py-20">
                <div className="text-center">
                  <div className="inline-block animate-spin rounded-full h-16 w-16 border-4 border-indigo-200 border-t-indigo-600 mb-4"></div>
                  <p className="text-lg font-medium text-gray-700">AI is analyzing your report...</p>
                  {/* The upstream takes minutes, not moments. Saying "a few
                      moments" makes a working request look broken and invites
                      the reader to reload and start the wait over. */}
                  <p className="text-sm text-gray-500 mt-2">
                    This usually takes one to two minutes. Please keep this page open.
                  </p>
                </div>
              </div>
            )}

            {explanation && (
              <div className="space-y-6 animate-fadeIn">
                {/* Key Takeaway */}
                <div className="bg-blue-50 border-l-4 border-blue-500 p-6 rounded-r-xl shadow-sm">
                  <h3 className="font-bold text-blue-900 text-lg mb-3 flex items-center">
                    <svg className="w-5 h-5 mr-2" fill="currentColor" viewBox="0 0 20 20">
                      <path fillRule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7-4a1 1 0 11-2 0 1 1 0 012 0zM9 9a1 1 0 000 2v3a1 1 0 001 1h1a1 1 0 100-2v-3a1 1 0 00-1-1H9z" clipRule="evenodd" />
                    </svg>
                    Key Takeaway
                  </h3>
                  {/* Only ever render what the API actually returned. Never
                      substitute placeholder clinical text: a hardcoded fallback
                      here tells a patient their scan is clear regardless of
                      what their report says. */}
                  <p className="text-blue-900 leading-relaxed text-base whitespace-pre-line">
                    {explanation.summary}
                  </p>
                </div>

                {/* Detailed Explanation */}
                {explanation.plain_language && (
                  <div>
                    <h3 className="text-xl font-bold text-gray-900 mb-4">What This Means</h3>
                    <div className="prose prose-blue max-w-none">
                      <p className="text-gray-700 leading-relaxed whitespace-pre-line">
                        {explanation.plain_language}
                      </p>
                    </div>
                  </div>
                )}

                {/* Medical Terms Glossary, built from the terms the API returned */}
                {explanation.key_terms && Object.keys(explanation.key_terms).length > 0 && (
                  <div className="p-6 bg-gray-50 rounded-xl border border-gray-200">
                    <h4 className="text-lg font-bold text-gray-900 mb-4">Medical Terms Glossary</h4>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                      {Object.entries(explanation.key_terms).map(([term, definition]) => (
                        <div key={term} className="p-4 bg-white rounded-lg shadow-sm border border-gray-100">
                          <h5 className="font-bold text-gray-900 mb-1 capitalize">{term}:</h5>
                          <p className="text-sm text-gray-600">{String(definition)}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Framing. This tool explains a report a clinician has already
                    written; it does not read images and does not diagnose. */}
                <div className="p-5 bg-amber-50 border border-amber-200 rounded-xl">
                  <h4 className="font-bold text-amber-900 mb-2">Before your appointment</h4>
                  <p className="text-sm text-amber-900 leading-relaxed">
                    This is a plain-language explanation of the report your radiologist
                    wrote. It is not a diagnosis and it does not replace your doctor.
                    Bring your questions to your appointment, and if your symptoms are
                    getting worse or you feel unwell, contact your care team or local
                    emergency service now.
                  </p>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* How to Use Section */}
        <div className="mt-8 bg-white rounded-2xl shadow-lg p-6 border border-gray-100">
          <details className="group">
            <summary className="cursor-pointer list-none flex items-center justify-between font-semibold text-gray-900 text-lg">
              <span className="flex items-center">
                <span className="text-2xl mr-3">?</span>
                How to Use
              </span>
              <span className="transition-transform duration-200 group-open:rotate-180">
                <svg className="w-6 h-6 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                </svg>
              </span>
            </summary>
            <div className="mt-6 text-gray-700 space-y-3 pl-11">
              <p><strong className="text-gray-900">1. Upload your report:</strong> Copy and paste the radiology report text from your patient portal or email.</p>
              <p><strong className="text-gray-900">2. Select reading level:</strong> Choose how technical you want the explanation to be.</p>
              <p><strong className="text-gray-900">3. Get your explanation:</strong> Our AI will break down the medical jargon into clear, understandable language.</p>
              <p><strong className="text-gray-900">4. Review the glossary:</strong> Learn what common medical terms mean in simple language.</p>
              <p className="pt-4 border-t border-gray-200 text-xs text-gray-500">
                <strong>Important:</strong> This tool is for educational purposes only. Always discuss your results with your healthcare provider.
              </p>
            </div>
          </details>
        </div>

        {/* Disclaimer */}
        <div className="mt-6 text-center">
          <p className="text-sm text-gray-500">
            <span className="inline-flex items-center">
              <svg className="w-4 h-4 mr-1 text-amber-500" fill="currentColor" viewBox="0 0 20 20">
                <path fillRule="evenodd" d="M8.257 3.099c.765-1.36 2.722-1.36 3.486 0l5.58 9.92c.75 1.334-.213 2.98-1.742 2.98H4.42c-1.53 0-2.493-1.646-1.743-2.98l5.58-9.92zM11 13a1 1 0 11-2 0 1 1 0 012 0zm-1-8a1 1 0 00-1 1v3a1 1 0 002 0V6a1 1 0 00-1-1z" clipRule="evenodd" />
              </svg>
              <strong>Disclaimer:</strong>
            </span>
            {" "}This tool is for research and educational purposes only. Not for clinical diagnosis.
          </p>
        </div>
      </main>
    </div>
  );
}

