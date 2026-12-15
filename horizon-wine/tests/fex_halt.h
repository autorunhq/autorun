// Runs translated code until its HLT. FEX takes that for a fault of the guest
// and hands it to the frontend, as its own TestHarnessRunner has it.
#pragma once

#include <FEXCore/Core/Context.h>
#include <FEXCore/Debug/InternalThreadState.h>
#include <csetjmp>
#include <cstdint>
#include <cstdlib>

namespace fex_halt {
inline thread_local jmp_buf back;

[[noreturn]] inline void halted(FEXCore::Context::Context*, FEXCore::Core::CpuStateFrame* frame) {
  if (*reinterpret_cast<const uint8_t*>(frame->State.rip) != 0xf4) std::abort();
  longjmp(back, 1);
}

inline void execute(FEXCore::Context::Context* context, FEXCore::Core::InternalThreadState* thread) {
  thread->CurrentFrame->Pointers.SynchronousExceptionHandler = reinterpret_cast<uintptr_t>(&halted);
  if (setjmp(back)) return;
  context->ExecuteThread(thread);
  std::abort();
}
} // namespace fex_halt
