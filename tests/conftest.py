from __future__ import annotations

from datetime import date, timedelta

import pytest

from netex_nl_validator import reference
from lxml import etree

from netex_nl_validator.model import FileReport
from netex_nl_validator.validate import Options, validate_document

FROM = date.today() + timedelta(days=7)
TO = FROM + timedelta(days=9)


def _d(d: date) -> str:
    return f"{d.isoformat()}T00:00:00"


def variant(n: int, text: str = "Eindhalte") -> str:
    return f"""
        <DestinationDisplayVariant id="NL:TST:DestinationDisplayVariant:B-{n}" version="1">
          <Extensions><MaxLength>NL:BISON:DisplayTextLength:{n}</MaxLength></Extensions>
          <DestinationDisplayVariantMediaType>any</DestinationDisplayVariantMediaType>
          <Name>{text}</Name>
        </DestinationDisplayVariant>"""


def journey(ident: str, number: str = "1", ac: str = "NL:TST:AvailabilityCondition:1") -> str:
    return f"""
          <ServiceJourney id="NL:TST:ServiceJourney:{ident}" version="1">
            <validityConditions><AvailabilityConditionRef version="1" ref="{ac}"/></validityConditions>
            <privateCodes><PrivateCode type="JourneyNumber">{number}</PrivateCode></privateCodes>
            <DepartureTime>08:00:00</DepartureTime>
            <ServiceJourneyPatternRef version="1" ref="NL:TST:ServiceJourneyPattern:AB"/>
            <TimeDemandTypeRef version="1" ref="NL:TST:TimeDemandType:AB"/>
          </ServiceJourney>"""


# A small but complete NeTEx-NL 9.4.0 'dienstregeling' delivery that satisfies every profile rule.
VALID_DRG = f"""<?xml version="1.0" encoding="UTF-8"?>
<PublicationDelivery xmlns="http://www.netex.org.uk/netex" xmlns:gml="http://www.opengis.net/gml/3.2" version="ntx:1.1">
  <PublicationTimestamp>2026-01-01T00:00:00Z</PublicationTimestamp>
  <ParticipantRef>TST</ParticipantRef>
  <dataObjects>
    <CompositeFrame id="NL:TST:CompositeFrame:1" version="1">
      <ValidBetween><FromDate>{_d(FROM)}</FromDate><ToDate>{_d(TO)}</ToDate></ValidBetween>
      <TypeOfFrameRef ref="NL:BISON:TypeOfFrame:NL_TT_BASELINE" version="9.4.0"/>
      <FrameDefaults>
        <DefaultCodespaceRef ref="NL:BISON:Codespace:TST"/>
        <DefaultDataSourceRef version="1" ref="NL:TST:DataSource:TST"/>
        <DefaultResponsibilitySetRef version="1" ref="NL:TST:ResponsibilitySet:Partitie"/>
        <DefaultLocale><TimeZone>Europe/Amsterdam</TimeZone><DefaultLanguage>nl</DefaultLanguage></DefaultLocale>
        <DefaultLocationSystem>EPSG:4326</DefaultLocationSystem>
        <DefaultSystemOfUnits>SiMetres</DefaultSystemOfUnits>
        <DefaultCurrency>EUR</DefaultCurrency>
      </FrameDefaults>
      <frames>
        <ResourceFrame id="NL:TST:ResourceFrame:1" version="1">
          <TypeOfFrameRef ref="NL:BISON:TypeOfFrame:NL_TT_RESOURCE" version="9.4.0"/>
          <dataSources>
            <DataSource id="NL:TST:DataSource:TST" version="1"><Name>Test</Name><ShortName>TST</ShortName></DataSource>
          </dataSources>
          <responsibilitySets>
            <ResponsibilitySet id="NL:TST:ResponsibilitySet:Partitie" version="1">
              <roles>
                <ResponsibilityRoleAssignment id="NL:TST:ResponsibilityRoleAssignment:Partitie" version="1">
                  <ResponsibleAreaRef nameOfRefClass="TransportAdministrativeZone" version="1"
                                      ref="NL:TST:TransportAdministrativeZone:TST"/>
                </ResponsibilityRoleAssignment>
              </roles>
            </ResponsibilitySet>
          </responsibilitySets>
          <organisations>
            <Operator id="NL:TST:Operator:TST" version="1"><Name>Test BV</Name><ShortName>TST</ShortName></Operator>
          </organisations>
          <vehicleTypes>
            <VehicleType id="NL:TST:VehicleType:BUS" version="1">
              <Name>Standaardbus</Name>
              <Description>12-meter lagevloerbus</Description>
              <FuelType>diesel</FuelType>
              <TransportMode>bus</TransportMode>
              <capacities>
                <PassengerCapacity id="NL:TST:PassengerCapacity:BUS" version="1">
                  <FareClass>any</FareClass>
                  <TotalCapacity>80</TotalCapacity>
                  <SeatingCapacity>35</SeatingCapacity>
                  <StandingCapacity>45</StandingCapacity>
                  <SpecialPlaceCapacity>4</SpecialPlaceCapacity>
                  <PushchairCapacity>1</PushchairCapacity>
                  <WheelchairPlaceCapacity>1</WheelchairPlaceCapacity>
                </PassengerCapacity>
              </capacities>
              <LowFloor>true</LowFloor>
              <HasLiftOrRamp>true</HasLiftOrRamp>
              <Length>12</Length>
              <facilities>
                <ServiceFacilitySet id="NL:TST:ServiceFacilitySet:BUS" version="1">
                  <PassengerCommsFacilityList>freeWifi</PassengerCommsFacilityList>
                  <VehicleAccessFacilityList>manualRamp</VehicleAccessFacilityList>
                </ServiceFacilitySet>
              </facilities>
            </VehicleType>
          </vehicleTypes>
          <zones>
            <TransportAdministrativeZone id="NL:TST:TransportAdministrativeZone:TST" version="1">
              <Name>Partitie</Name><ShortName>TST</ShortName>
            </TransportAdministrativeZone>
          </zones>
        </ResourceFrame>
        <ServiceFrame id="NL:TST:ServiceFrame:1" version="1">
          <TypeOfFrameRef ref="NL:BISON:TypeOfFrame:NL_TT_SERVICE" version="9.4.0"/>
          <routePoints>
            <RoutePoint id="NL:TST:RoutePoint:A" version="1"><Location><gml:pos>52.000000 5.000000</gml:pos></Location></RoutePoint>
            <RoutePoint id="NL:TST:RoutePoint:B" version="1"><Location><gml:pos>52.010000 5.000000</gml:pos></Location></RoutePoint>
          </routePoints>
          <routeLinks>
            <RouteLink id="NL:TST:RouteLink:AB" version="1">
              <Distance>1200</Distance>
              <gml:LineString gml:id="RL_AB"><gml:posList>52.000000 5.000000 52.005000 5.001000 52.010000 5.000000</gml:posList></gml:LineString>
              <FromPointRef version="1" ref="NL:TST:RoutePoint:A"/>
              <ToPointRef version="1" ref="NL:TST:RoutePoint:B"/>
            </RouteLink>
          </routeLinks>
          <routes>
            <Route id="NL:TST:Route:AB" version="1">
              <LineRef version="1" ref="NL:TST:Line:1"/>
              <DirectionType>outbound</DirectionType>
              <pointsInSequence>
                <PointOnRoute id="NL:TST:PointOnRoute:A" version="1" order="1">
                  <RoutePointRef version="1" ref="NL:TST:RoutePoint:A"/>
                  <OnwardRouteLinkRef version="1" ref="NL:TST:RouteLink:AB"/>
                </PointOnRoute>
                <PointOnRoute id="NL:TST:PointOnRoute:B" version="1" order="2">
                  <RoutePointRef version="1" ref="NL:TST:RoutePoint:B"/>
                </PointOnRoute>
              </pointsInSequence>
            </Route>
          </routes>
          <lines>
            <Line id="NL:TST:Line:1" version="1">
              <privateCodes><PrivateCode type="LinePlanningNumber">1</PrivateCode></privateCodes>
              <Name>A - B</Name>
              <TransportMode>bus</TransportMode>
              <TransportSubmode><BusSubmode>localBus</BusSubmode></TransportSubmode>
              <OperatorRef version="1" ref="NL:TST:Operator:TST"/>
              <TypeOfServiceRef version="any" ref="NL:BISON:TypeOfService:Standaard"/>
              <Monitored>true</Monitored>
              <AccessibilityAssessment id="NL:TST:AccessibilityAssessment:1" version="1">
                <MobilityImpairedAccess>true</MobilityImpairedAccess>
              </AccessibilityAssessment>
            </Line>
          </lines>
          <destinationDisplays>
            <DestinationDisplay id="NL:TST:DestinationDisplay:B" version="1">
              <privateCodes><PrivateCode type="DestinationCode">1</PrivateCode></privateCodes>
              <Name>Eindhalte</Name>
              <FrontText>Eindhalte</FrontText>
              <variants>{variant(16)}{variant(19)}{variant(21)}{variant(24)}
              </variants>
            </DestinationDisplay>
          </destinationDisplays>
          <scheduledStopPoints>
            <ScheduledStopPoint id="NL:TST:ScheduledStopPoint:A" version="1">
              <privateCodes><PrivateCode type="UserStopCode">1001</PrivateCode></privateCodes>
              <Name>Begin</Name>
              <Location><gml:pos>52.000000 5.000000</gml:pos></Location>
              <projections>
                <PointProjection id="NL:TST:PointProjection:A" version="1">
                  <ProjectToPointRef nameOfRefClass="RoutePoint" version="1" ref="NL:TST:RoutePoint:A"/>
                </PointProjection>
              </projections>
            </ScheduledStopPoint>
            <ScheduledStopPoint id="NL:TST:ScheduledStopPoint:B" version="1">
              <privateCodes><PrivateCode type="UserStopCode">1002</PrivateCode></privateCodes>
              <Name>Eind</Name>
              <Location><gml:pos>52.010000 5.000000</gml:pos></Location>
              <projections>
                <PointProjection id="NL:TST:PointProjection:B" version="1">
                  <ProjectToPointRef nameOfRefClass="RoutePoint" version="1" ref="NL:TST:RoutePoint:B"/>
                </PointProjection>
              </projections>
            </ScheduledStopPoint>
          </scheduledStopPoints>
          <stopAssignments>
            <PassengerStopAssignment id="NL:TST:PassengerStopAssignment:A" version="1" order="1">
              <ScheduledStopPointRef version="1" ref="NL:TST:ScheduledStopPoint:A"/>
              <QuayRef version="any" ref="NL:CHB:Quay:1001"/>
            </PassengerStopAssignment>
            <PassengerStopAssignment id="NL:TST:PassengerStopAssignment:B" version="1" order="1">
              <ScheduledStopPointRef version="1" ref="NL:TST:ScheduledStopPoint:B"/>
              <QuayRef version="any" ref="NL:CHB:Quay:1002"/>
            </PassengerStopAssignment>
          </stopAssignments>
          <timingLinks>
            <TimingLink id="NL:TST:TimingLink:AB" version="1">
              <Distance>1200</Distance>
              <FromPointRef nameOfRefClass="ScheduledStopPoint" version="1" ref="NL:TST:ScheduledStopPoint:A"/>
              <ToPointRef nameOfRefClass="ScheduledStopPoint" version="1" ref="NL:TST:ScheduledStopPoint:B"/>
            </TimingLink>
          </timingLinks>
          <journeyPatterns>
            <ServiceJourneyPattern id="NL:TST:ServiceJourneyPattern:AB" version="1">
              <RouteRef version="1" ref="NL:TST:Route:AB"/>
              <DestinationDisplayRef version="1" ref="NL:TST:DestinationDisplay:B"/>
              <pointsInSequence>
                <StopPointInJourneyPattern id="NL:TST:StopPointInJourneyPattern:AB-1" version="1" order="1">
                  <ScheduledStopPointRef version="1" ref="NL:TST:ScheduledStopPoint:A"/>
                  <OnwardTimingLinkRef version="1" ref="NL:TST:TimingLink:AB"/>
                  <IsWaitPoint>true</IsWaitPoint>
                  <ForAlighting>false</ForAlighting>
                </StopPointInJourneyPattern>
                <StopPointInJourneyPattern id="NL:TST:StopPointInJourneyPattern:AB-2" version="1" order="2">
                  <ScheduledStopPointRef version="1" ref="NL:TST:ScheduledStopPoint:B"/>
                  <ForBoarding>false</ForBoarding>
                </StopPointInJourneyPattern>
              </pointsInSequence>
            </ServiceJourneyPattern>
          </journeyPatterns>
          <timeDemandTypes>
            <TimeDemandType id="NL:TST:TimeDemandType:AB" version="1">
              <runTimes>
                <JourneyRunTime id="NL:TST:JourneyRunTime:AB" version="1">
                  <TimingLinkRef version="1" ref="NL:TST:TimingLink:AB"/>
                  <RunTime>PT120S</RunTime>
                </JourneyRunTime>
              </runTimes>
            </TimeDemandType>
          </timeDemandTypes>
        </ServiceFrame>
        <TimetableFrame id="NL:TST:TimetableFrame:1" version="1">
          <TypeOfFrameRef ref="NL:BISON:TypeOfFrame:NL_TT_TIMETABLE" version="9.4.0"/>
          <contentValidityConditions>
            <AvailabilityCondition id="NL:TST:AvailabilityCondition:1" version="1">
              <FromDate>{_d(FROM)}</FromDate>
              <ToDate>{_d(TO)}</ToDate>
              <ValidDayBits>1111100000</ValidDayBits>
            </AvailabilityCondition>
            <AvailabilityCondition id="NL:TST:AvailabilityCondition:2" version="1">
              <FromDate>{_d(FROM)}</FromDate>
              <ToDate>{_d(TO)}</ToDate>
              <ValidDayBits>0000011111</ValidDayBits>
            </AvailabilityCondition>
          </contentValidityConditions>
          <vehicleJourneys>{journey("1", "1")}{journey("2", "1", "NL:TST:AvailabilityCondition:2")}
          </vehicleJourneys>
        </TimetableFrame>
        <ServiceCalendarFrame id="NL:TST:ServiceCalendarFrame:1" version="1">
          <TypeOfFrameRef ref="NL:BISON:TypeOfFrame:NL_TT_CALENDAR" version="9.4.0"/>
          <dayTypes>
            <DayType id="NL:TST:DayType:1" version="1">
              <properties><PropertyOfDay><DaysOfWeek>Monday Tuesday</DaysOfWeek></PropertyOfDay></properties>
            </DayType>
          </dayTypes>
          <dayTypeAssignments>
            <DayTypeAssignment id="NL:TST:DayTypeAssignment:1" version="1" order="1">
              <Date>{FROM.isoformat()}</Date>
              <DayTypeRef version="1" ref="NL:TST:DayType:1"/>
            </DayTypeAssignment>
          </dayTypeAssignments>
        </ServiceCalendarFrame>
      </frames>
    </CompositeFrame>
  </dataObjects>
</PublicationDelivery>
"""


def run(xml: str, **opts) -> FileReport:
    doc = etree.ElementTree(etree.fromstring(xml.encode(), etree.XMLParser(remove_blank_text=True)))
    report = FileReport(path="test.xml")
    validate_document(doc, report, Options(**{"xsd": "none", **opts}))
    return report


@pytest.fixture
def valid_xml() -> str:
    return VALID_DRG


# Everything the sample delivery points at but does not carry: the CHB quays, the BISON
# enumerations, the DOVA lists. In production those come from the mirrored reference data, and
# both the Referenties rule and the schema's keyrefs resolve against them, so the tests load
# them too -- otherwise --xsd-kind constraints reports every central reference as missing.
def _external_ids(xml: str) -> frozenset[str]:
    root = etree.fromstring(xml.encode())
    defined = {el.get("id") for el in root.iter() if el.get("id")}
    return frozenset(el.get("ref") for el in root.iter()
                     if el.get("ref") and el.get("ref") not in defined)


CENTRAL_IDS = _external_ids(VALID_DRG)


@pytest.fixture(autouse=True)
def _central_reference_data():
    reference.set_reference_data(CENTRAL_IDS)
    yield
    reference.set_reference_data(frozenset())
