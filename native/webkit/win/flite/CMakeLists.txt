# Flite 2.2 for the Windows port's speech synthesis (win/0020): the library WebKit's Flite source loads (flite.dll)
# with its US English language, the CMU lexicon and the four voices WebKitGTK registers (kal, slt, rms, awb), as
# Flite's own Makefiles list them. No audio driver (WebKit takes the wave), no sockets, Win32 file mapping, as
# Flite's configure sets for mingw. build-flite.ps1 runs it on the pinned source tarball.
cmake_minimum_required(VERSION 3.20)
project(flite C)
set(F ${FLITE_SOURCE})

set(SOURCES
  src/audio/auclient.c src/audio/auserver.c src/audio/audio.c src/audio/au_streaming.c src/audio/au_none.c
  src/cg/cst_cg.c src/cg/cst_mlsa.c src/cg/cst_mlpg.c src/cg/cst_vc.c src/cg/cst_cg_load_voice.c
  src/cg/cst_cg_dump_voice.c src/cg/cst_cg_map.c src/cg/cst_spamf0.c
  src/hrg/cst_utterance.c src/hrg/cst_relation.c src/hrg/cst_item.c src/hrg/cst_ffeature.c src/hrg/cst_rel_io.c
  src/lexicon/cst_lexicon.c src/lexicon/cst_lts.c src/lexicon/cst_lts_rewrites.c
  src/regex/cst_regex.c src/regex/regexp.c src/regex/regsub.c
  src/speech/cst_wave.c src/speech/cst_wave_io.c src/speech/cst_track.c src/speech/cst_track_io.c
  src/speech/cst_wave_utils.c src/speech/cst_lpcres.c src/speech/rateconv.c src/speech/g721.c src/speech/g72x.c
  src/speech/g723_24.c src/speech/g723_40.c
  src/stats/cst_cart.c src/stats/cst_viterbi.c src/stats/cst_ss.c
  src/synth/cst_synth.c src/synth/cst_utt_utils.c src/synth/cst_voice.c src/synth/cst_phoneset.c
  src/synth/cst_ffeatures.c src/synth/cst_ssml.c src/synth/flite.c
  src/utils/cst_alloc.c src/utils/cst_error.c src/utils/cst_string.c src/utils/cst_wchar.c
  src/utils/cst_tokenstream.c src/utils/cst_val.c src/utils/cst_features.c src/utils/cst_endian.c
  src/utils/cst_socket.c src/utils/cst_val_const.c src/utils/cst_val_user.c src/utils/cst_args.c src/utils/cst_url.c
  src/utils/cst_mmap_win32.c src/utils/cst_file_stdio.c
  src/wavesynth/cst_units.c src/wavesynth/cst_clunits.c src/wavesynth/cst_diphone.c src/wavesynth/cst_sigpr.c
  src/wavesynth/cst_sts.c src/wavesynth/cst_reflpc.c
  lang/usenglish/us_int_accent_cart.c lang/usenglish/us_int_tone_cart.c lang/usenglish/us_f0_model.c
  lang/usenglish/us_dur_stats.c lang/usenglish/us_durz_cart.c lang/usenglish/us_f0lr.c lang/usenglish/us_phoneset.c
  lang/usenglish/us_ffeatures.c lang/usenglish/us_phrasing_cart.c lang/usenglish/us_gpos.c lang/usenglish/us_text.c
  lang/usenglish/us_expand.c lang/usenglish/us_nums_cart.c lang/usenglish/us_aswd.c lang/usenglish/usenglish.c
  lang/usenglish/us_pos_cart.c
  lang/cmulex/cmu_lts_rules.c lang/cmulex/cmu_lts_model.c lang/cmulex/cmu_lex.c lang/cmulex/cmu_lex_entries.c
  lang/cmulex/cmu_lex_data.c lang/cmulex/cmu_postlex.c
)
list(TRANSFORM SOURCES PREPEND ${F}/)
add_library(flite SHARED ${SOURCES})
target_include_directories(flite PRIVATE ${F}/include ${F}/lang/usenglish ${F}/lang/cmulex)
set(DEFINES CST_NO_SOCKETS UNDER_WINDOWS WIN32 CST_AUDIO_NONE _CRT_SECURE_NO_WARNINGS)
target_compile_definitions(flite PRIVATE ${DEFINES})
set_target_properties(flite PROPERTIES WINDOWS_EXPORT_ALL_SYMBOLS ON)

# the four voices in the same DLL: on Windows a DLL's data is imported only with __declspec(dllimport), which Flite's
# headers lack, and the voices use the library's constant values (WebKit loads it at first use: win/0020)
set(VOICE_kal cmu_us_kal_diphone.c cmu_us_kal.c cmu_us_kal_lpc.c cmu_us_kal_res.c cmu_us_kal_residx.c
  cmu_us_kal_ressize.c)
foreach (v slt rms awb)
  set(VOICE_${v} cmu_us_${v}.c cmu_us_${v}_cg_single_mcep_trees.c cmu_us_${v}_cg.c cmu_us_${v}_cg_single_params.c
    cmu_us_${v}_cg_durmodel.c cmu_us_${v}_cg_phonestate.c cmu_us_${v}_cg_f0_trees.c cmu_us_${v}_spamf0_accent.c
    cmu_us_${v}_spamf0_phrase.c cmu_us_${v}_spamf0_accent_params.c)
endforeach ()
foreach (v kal slt rms awb)
  list(TRANSFORM VOICE_${v} PREPEND ${F}/lang/cmu_us_${v}/)
  # each voice's own voxdefs.h and file-local names: an object library per voice, its directory first
  add_library(voice_${v} OBJECT ${VOICE_${v}})
  target_include_directories(voice_${v} PRIVATE ${F}/lang/cmu_us_${v} ${F}/include ${F}/lang/usenglish ${F}/lang/cmulex)
  target_compile_definitions(voice_${v} PRIVATE ${DEFINES})
  target_sources(flite PRIVATE $<TARGET_OBJECTS:voice_${v}>)
endforeach ()
install(TARGETS flite RUNTIME DESTINATION bin ARCHIVE DESTINATION lib)
install(DIRECTORY ${F}/include/ DESTINATION include/flite)
