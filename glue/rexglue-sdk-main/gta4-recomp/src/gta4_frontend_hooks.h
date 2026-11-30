#pragma once

#include <cstdint>
#include <filesystem>

#include "gta4_frontend_menu_policy.h"

struct PPCContext;

namespace gta4::frontend_menu {

void SetConfigPath(std::filesystem::path path);
void DrawSliders(PPCContext& ctx, uint8_t* base);
bool SwitchPauseTab(PPCContext& parent, uint8_t* base, policy::PauseTabDirection direction,
                    uint32_t* previous_screen = nullptr, uint32_t* target_screen = nullptr);
// How sub_8224FFC8 must answer an event query while SwitchPauseTab runs the
// retail tab bar handler.
policy::ForcedQuery ForcedTabQuery(uint32_t caller, uint32_t event);

}  // namespace gta4::frontend_menu
