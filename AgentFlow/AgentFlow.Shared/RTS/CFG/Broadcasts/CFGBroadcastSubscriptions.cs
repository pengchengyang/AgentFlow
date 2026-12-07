// -----------------------------------------------------------------------
// <copyright company="Rolling Wireless SARL" file="CFGBroadcastSubscriptions.cs">
//     Copyright (c) Rolling Wireless SARL. All rights reserved.
// </copyright>
// -----------------------------------------------------------------------

namespace AgentFlow.Shared.RTS.CFG.Broadcasts;

/// <summary>
/// Broadcast subscription names shared by RTS nodes and GUI consumers.
/// Keep these values centralized so publishers and subscribers cannot drift apart.
/// </summary>
public static class CFGBroadcastSubscriptions
{
    /// <summary>Subscription used to exchange launcher settings between nodes and GUI hosts.</summary>
    public const string CFGLauncherSettings = "FACT.Launcher.Settings.48D865B9-AB18-4DD0-A7A8-0F79D63EEDBB";

    /// <summary>Subscription used to send a launcher start request.</summary>
    public const string CFGLauncherStart = "FACT.Launcher.Start.660079D0-4F28-4B98-8C7D-81EF060AC9DD";

    /// <summary>Subscription used to return the correlated launcher start reply.</summary>
    public const string CFGLauncherStartReply = "FACT.Launcher.Start.Reply.C394EB3B-0382-45B2-A27A-91E82FD37917";

    /// <summary>Subscription used to broadcast a launcher stop request or signal.</summary>
    public const string CFGLauncherStop = "FACT.Launcher.Stop.628779B8-57FF-407F-B252-FD9C448B67CC";

    /// <summary>Subscription used to broadcast a successfully dispatched FACT command.</summary>
    public const string CFGLauncherCommand = "FACT.Launcher.Command.C3578D71-A049-43B8-AFE1-2482C1D0FFDD";

    /// <summary>Subscription used to publish UserSettings GUID dictionaries for CFG consumers.</summary>
    public const string CFGUserSettingsGuid = "CFG.UserSettings.Guid.D7D7367B-61A4-4CE7-B41B-E2E1E4B55F91";

    /// <summary>Subscription used to publish parsed PRI file settings as a keyed Sample dictionary.</summary>
    public const string CFGPriFileSettings = "Pri.File.Settings.00850D6A-1F19-4040-B2D2-BA4E3E8E0F93";

    /// <summary>Subscription used to publish the original FACT Flat File XML text as one StringSample.</summary>
    public const string CFGFactFlatFileXml = "FACT.FlatFile.Xml.17135905-2023-4B95-A82D-2041AAF75094";

    /// <summary>Subscription used to publish the normalized FACT Flat File JSON text as one StringSample.</summary>
    public const string CFGFactFlatFileJson = "FACT.FlatFile.Json.F13B9428-A945-4982-9B1E-A1862EB8A55E";

    /// <summary>Subscription used by Node.AutoRunStop to broadcast the stop request payload.</summary>
    public const string CFGAutoStopExit = "Workflow.AutoStop.Exit.5526559F-0CEF-4728-90F2-C87943496AA8";

    /// <summary>Subscription used to publish pass, fail, total, and yield values.</summary>
    public const string CFGPassFailTotalYield = "Pass.Fail.Total.Yield.0314C9D4-964F-4520-AC02-8E1A8729754A";

    /// <summary>Subscription used to broadcast the Ini File Converter settings JSON text.</summary>
    public const string CFGIniFileSettings = "Ini.File.Settings.3F9A1C6E-8B24-47D5-9E1A-C07D52B84A16";

    /// <summary>Subscription used by the CFG Settings page to save edited settings back to the RWI file.</summary>
    public const string CFGIniFileSettingsSave = "Ini.File.Settings.Save.7C4E2A90-5B1D-4F6A-9E3C-2D8A61B0F453";
}

/// <summary>Shared payload values for the launcher start request/reply protocol.</summary>
public static class CFGLauncherStartSignals
{
    public const string CFGRequest = "Run.5E789207-406A-482B-8362-FE093FE615A4";
    public const string CFGStarted = "Running.AD263DB8-07E0-46C6-A506-A1D18E42F4B7";
}
